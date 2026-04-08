#!/usr/bin/env python3
import os, requests, random, hashlib, uuid, time, logging
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from threading import Lock

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s", datefmt="%H:%M:%S")
log = logging.getLogger()

API_KEY    = os.environ.get("FIREBASE_API_KEY",    "AIzaSyDBefDvlrg1n7haTuoiQqekKoV139BmK5c")
PROJECT_ID = os.environ.get("FIREBASE_PROJECT_ID", "nequi-comprobantes")
EMAIL      = os.environ.get("FIREBASE_EMAIL",      "3998880000@gmail.com")
PASSWORD   = os.environ.get("FIREBASE_PASSWORD",   "0000##")
WORKERS    = int(os.environ.get("WORKERS", "150"))  # hilos concurrentes

SIGN_IN_URL = f"https://identitytoolkit.googleapis.com/v1/accounts:signInWithPassword?key={API_KEY}"
REFRESH_URL = f"https://securetoken.googleapis.com/v1/token?key={API_KEY}"
FS_BASE     = f"https://firestore.googleapis.com/v1/projects/{PROJECT_ID}/databases/(default)/documents"

session = {"idToken": None, "refreshToken": None, "uid": None, "expiresAt": 0}
token_lock = Lock()

def login():
    r = requests.post(SIGN_IN_URL, json={"email": EMAIL, "password": PASSWORD, "returnSecureToken": True}, timeout=15)
    r.raise_for_status()
    d = r.json()
    session.update(idToken=d["idToken"], refreshToken=d["refreshToken"], uid=d["localId"],
                   expiresAt=int(time.time()) + int(d["expiresIn"]) - 60)
    log.info(f"✅ Login OK — uid: {session['uid']}")

def refresh():
    r = requests.post(REFRESH_URL, json={"grant_type": "refresh_token", "refresh_token": session["refreshToken"]}, timeout=15)
    r.raise_for_status()
    d = r.json()
    session.update(idToken=d["id_token"], refreshToken=d["refresh_token"], uid=d["user_id"],
                   expiresAt=int(time.time()) + int(d["expires_in"]) - 60)

def get_token():
    with token_lock:
        if not session["idToken"] or time.time() >= session["expiresAt"]:
            refresh() if session["refreshToken"] else login()
    return session["idToken"]

def fs(v):
    if isinstance(v, bool): return {"booleanValue": v}
    if isinstance(v, int):  return {"integerValue": str(v)}
    if v is None:           return {"nullValue": None}
    return {"stringValue": str(v)}

def write_movement():
    h    = hashlib.sha1(uuid.uuid4().bytes).hexdigest()
    name = h[:12].upper()
    doc  = {
        "amount":      fs(str(random.randrange(1_000, 2_000_001, 1_000))),
        "name":        fs(name),
        "recipient":   fs(name),
        "sender":      fs(None),
        "numeronequi": fs(f"3{random.randint(0, 999_999_999):09d}"),
        "mvalue":      fs(f"M{h[12:20].upper()}"),
        "msj":         fs(""),
        "date":        {"timestampValue": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")},
        "type":        fs("voucher"),
        "banco":       fs(None),
        "MVALUE":      fs(None),
        "qr_data":     fs(""),
        "keyVoucher":  fs(None),
        "isQrPayment": fs(False),
        "iskeybreb":   fs(False),
        "isqrbreb":    fs(False),
    }
    uid = session["uid"]
    r = requests.post(
        f"{FS_BASE}/users/{uid}/movements",
        headers={"Authorization": f"Bearer {get_token()}", "Content-Type": "application/json"},
        json={"fields": doc},
        timeout=15,
    )
    r.raise_for_status()
    return r.json().get("name", "").split("/")[-1]

def main():
    for i in range(1, 6):
        try: login(); break
        except Exception as e:
            log.error(f"Login intento {i}/5 fallido: {e}")
            time.sleep(i * 5)
    else:
        raise SystemExit("No se pudo hacer login.")

    log.info(f"🚀 Corriendo con {WORKERS} workers en paralelo")
    total = 0
    errors = 0

    with ThreadPoolExecutor(max_workers=WORKERS) as pool:
        while True:
            futures = {pool.submit(write_movement): i for i in range(WORKERS)}
            for fut in as_completed(futures):
                try:
                    doc_id = fut.result()
                    total += 1
                    errors = 0
                    if total % 50 == 0:
                        log.info(f"📊 Total escritos: {total}")
                except Exception as e:
                    errors += 1
                    log.warning(f"❌ Error #{errors}: {e}")
                    if errors >= 20:
                        log.warning("Demasiados errores, re-login...")
                        try: login()
                        except: pass
                        errors = 0

if __name__ == "__main__":
    main()
