#!/usr/bin/env python3
import os, hashlib, uuid, random, time, logging
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from threading import Lock
import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s", datefmt="%H:%M:%S")
log = logging.getLogger()

# ─── Config ───────────────────────────────────────────────────────────────────

API_KEY    = os.environ.get("FIREBASE_API_KEY",    "AIzaSyDBefDvlrg1n7haTuoiQqekKoV139BmK5c")
PROJECT_ID = os.environ.get("FIREBASE_PROJECT_ID", "nequi-comprobantes")
EMAIL      = os.environ.get("FIREBASE_EMAIL",      "3998880000@gmail.com")
PASSWORD   = os.environ.get("FIREBASE_PASSWORD",   "0000##")
WORKERS    = int(os.environ.get("WORKERS", "200"))

SIGN_IN_URL = f"https://identitytoolkit.googleapis.com/v1/accounts:signInWithPassword?key={API_KEY}"
REFRESH_URL = f"https://securetoken.googleapis.com/v1/token?key={API_KEY}"
FS_URL      = f"https://firestore.googleapis.com/v1/projects/{PROJECT_ID}/databases/(default)/documents"

# ─── HTTP session con connection pool y reintentos automáticos ────────────────
# Una sola sesión compartida = reutiliza conexiones TCP (no abre socket por petición)

def make_http_session():
    s = requests.Session()
    retry = Retry(
        total=5,
        backoff_factor=0.3,
        status_forcelist=[429, 500, 502, 503, 504],
        allowed_methods=["POST"],
    )
    adapter = HTTPAdapter(
        max_retries=retry,
        pool_connections=WORKERS,
        pool_maxsize=WORKERS + 20,
        pool_block=False,
    )
    s.mount("https://", adapter)
    return s

http = make_http_session()

# ─── Token (thread-safe con double-check) ────────────────────────────────────

token_lock = Lock()
session = {"idToken": None, "refreshToken": None, "uid": None, "expiresAt": 0}

def _do_login():
    r = http.post(SIGN_IN_URL, json={
        "email": EMAIL, "password": PASSWORD, "returnSecureToken": True
    }, timeout=20)
    r.raise_for_status()
    d = r.json()
    session.update(
        idToken=d["idToken"], refreshToken=d["refreshToken"],
        uid=d["localId"], expiresAt=int(time.time()) + int(d["expiresIn"]) - 120
    )
    log.info(f"✅ Login OK — uid: {session['uid']}")

def _do_refresh():
    r = http.post(REFRESH_URL, json={
        "grant_type": "refresh_token", "refresh_token": session["refreshToken"]
    }, timeout=20)
    r.raise_for_status()
    d = r.json()
    session.update(
        idToken=d["id_token"], refreshToken=d["refresh_token"],
        uid=d["user_id"], expiresAt=int(time.time()) + int(d["expires_in"]) - 120
    )
    log.info("🔄 Token renovado")

def get_token():
    # Sin lock si el token sigue vigente — mínimo contention entre 200 hilos
    if session["idToken"] and time.time() < session["expiresAt"]:
        return session["idToken"], session["uid"]
    with token_lock:
        # Double-check: otro hilo pudo haber renovado mientras esperábamos el lock
        if not session["idToken"] or time.time() >= session["expiresAt"]:
            _do_refresh() if session["refreshToken"] else _do_login()
    return session["idToken"], session["uid"]

# ─── Firestore helpers ────────────────────────────────────────────────────────

def fs(v):
    if isinstance(v, bool): return {"booleanValue": v}
    if v is None:           return {"nullValue": None}
    return {"stringValue": str(v)}

# Campos fijos armados una sola vez — todos los hilos los comparten (read-only)
_FIXED = {
    "type":        fs("voucher"),
    "banco":       fs(None),
    "MVALUE":      fs(None),
    "qr_data":     fs(""),
    "keyVoucher":  fs(None),
    "isQrPayment": fs(False),
    "iskeybreb":   fs(False),
    "isqrbreb":    fs(False),
    "sender":      fs(None),
    "msj":         fs(""),
}

# ─── Worker ───────────────────────────────────────────────────────────────────

def write_movement():
    token, uid = get_token()
    h      = hashlib.sha1(uuid.uuid4().bytes).hexdigest()
    name   = h[:12].upper()
    fields = {
        **_FIXED,
        "amount":      fs(str(random.randrange(1_000, 2_000_001, 1_000))),
        "name":        fs(name),
        "recipient":   fs(name),
        "numeronequi": fs(f"3{random.randint(0, 999_999_999):09d}"),
        "mvalue":      fs(f"M{h[12:20].upper()}"),
        "date":        {"timestampValue": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")},
    }
    r = http.post(
        f"{FS_URL}/users/{uid}/movements",
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
        json={"fields": fields},
        timeout=20,
    )
    r.raise_for_status()
    return r.json()["name"].split("/")[-1]

# ─── Loop principal ───────────────────────────────────────────────────────────

def main():
    for i in range(1, 7):
        try: _do_login(); break
        except Exception as e:
            wait = i * 5
            log.error(f"Login intento {i}/6: {e} — reintentando en {wait}s")
            time.sleep(wait)
    else:
        raise SystemExit("❌ No se pudo hacer login.")

    log.info(f"🚀 {WORKERS} workers activos")
    total   = 0
    errors  = 0
    t_start = time.time()

    with ThreadPoolExecutor(max_workers=WORKERS) as pool:
        while True:
            futures = {pool.submit(write_movement) for _ in range(WORKERS)}
            for fut in as_completed(futures):
                try:
                    fut.result()
                    total += 1
                    errors = 0
                    if total % 100 == 0:
                        rate = total / (time.time() - t_start)
                        log.info(f"📊 Total: {total:,} | ⚡ {rate:.1f} mov/s")
                except requests.HTTPError as e:
                    errors += 1
                    code = e.response.status_code if e.response is not None else "?"
                    log.warning(f"❌ HTTP {code} (#{errors})")
                    if code == 429:
                        time.sleep(2)
                except Exception as e:
                    errors += 1
                    log.warning(f"❌ {type(e).__name__}: {e} (#{errors})")

                if errors >= 30:
                    log.warning("⚠️ 30 errores seguidos — re-login y pausa 10s")
                    try: _do_login()
                    except: pass
                    time.sleep(10)
                    errors = 0

if __name__ == "__main__":
    main()
