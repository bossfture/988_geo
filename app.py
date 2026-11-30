"""
"Магазины рядом" — бот и мини-приложение для MAX.

Структура проекта:
  app.py              — этот файл: сервер (API, данные точек, админ-логика, вебхук бота)
  requirements.txt    — зависимости
  static/index.html   — мини-приложение для MAX
  static/admin.html   — страница админки

Запуск:
  export MAX_BOT_TOKEN="ваш_токен"
  export ADMIN_PASSWORD="секретный_пароль"
  export WEBHOOK_SECRET="случайная_строка_буквы_цифры_дефисы"
  uvicorn app:app --host 0.0.0.0 --port 8000

Снаружи нужен HTTPS на 443 (nginx + сертификат от доверенного ЦС или Минцифры) —
это требование платформы MAX для вебхука и мини-приложений.
"""
import csv
import hashlib
import hmac
import io
import json
import math
import os
import sqlite3
from urllib.parse import parse_qsl

import httpx
from fastapi import FastAPI, Request, HTTPException, UploadFile, File, Form
from fastapi.responses import Response, RedirectResponse, FileResponse

# ----------------------------- Настройки -----------------------------------

BOT_TOKEN = os.environ.get("MAX_BOT_TOKEN", "")
ADMIN_PASSWORD = os.environ.get("ADMIN_PASSWORD", "changeme")
# Секрет вебхука (задаётся при POST /subscriptions). Пусто = проверка выключена.
WEBHOOK_SECRET = os.environ.get("WEBHOOK_SECRET", "")
API_URL = "https://platform-api2.max.ru"
ADMIN_COOKIE = hashlib.sha256(ADMIN_PASSWORD.encode()).hexdigest()

BASE_DIR = os.path.dirname(os.path.abspath(__file__))

app = FastAPI(title="Магазины рядом")

# ----------------------------- База точек -----------------------------------

db = sqlite3.connect(os.path.join(BASE_DIR, "shops.db"), check_same_thread=False)
db.execute("""CREATE TABLE IF NOT EXISTS shops(
    id    INTEGER PRIMARY KEY,
    name  TEXT NOT NULL,
    address TEXT NOT NULL,
    lat   REAL NOT NULL,
    lon   REAL NOT NULL)""")
db.commit()

# --------------------- Валидация initData мини-приложения -------------------
# Алгоритм — официальный из документации MAX (dev.max.ru/docs/webapps/validation/):
# подпись HMAC-SHA256, ключ = HMAC-SHA256("WebAppData", BOT_TOKEN).

def validate_init_data(app_data: str) -> dict:
    if not app_data:
        raise HTTPException(401, "initData не передан")
    params = list(dict(parse_qsl(app_data, keep_blank_values=True)).items())
    original_hash = next((v for k, v in params if k == "hash"), None)
    if not original_hash:
        raise HTTPException(401, "в initData нет hash")
    to_sign = sorted((k, v) for k, v in params if k != "hash")
    launch_params = "\n".join(f"{k}={v}" for k, v in to_sign)
    secret_key = hmac.new(b"WebAppData", BOT_TOKEN.encode(), hashlib.sha256).digest()
    sign = hmac.new(secret_key, launch_params.encode(), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(sign, original_hash):
        raise HTTPException(401, "подпись не совпала")
    user = next((v for k, v in params if k == "user"), "{}")
    try:
        return json.loads(user)
    except json.JSONDecodeError:
        return {}

# --------------------------- Поиск ближайших --------------------------------

def dist(lat1, lon1, lat2, lon2):
    """Расстояние между двумя точками в км (гаверсинус)."""
    r = 6371
    p1, p2 = math.radians(lat1), math.radians(lat2)
    a = (math.sin((p2 - p1) / 2) ** 2
         + math.cos(p1) * math.cos(p2) * math.sin(math.radians(lon2 - lon1) / 2) ** 2)
    return 2 * r * math.asin(math.sqrt(a))

def nearest(lat, lon, limit=10):
    rows = db.execute("SELECT id, name, address, lat, lon FROM shops").fetchall()
    ranked = sorted(rows, key=lambda r: dist(lat, lon, r[3], r[4]))
    return [(r[0], r[1], r[2], r[3], r[4], round(dist(lat, lon, r[3], r[4]), 2))
            for r in ranked[:limit]]

# ----------------------------- Админ-авторизация ----------------------------

def admin_ok(req: Request):
    if req.cookies.get("admin") != ADMIN_COOKIE:
        raise HTTPException(401, "требуется вход в админку")

# ----------------------------- API мини-приложения --------------------------

@app.post("/api/nearby")
async def nearby(req: Request):
    body = await req.json()
    user = validate_init_data(body.get("init_data", ""))
    lat, lon = float(body["lat"]), float(body["lon"])
    return {
        "user_id": user.get("id"),
        "shops": [{"id": i, "name": n, "address": a, "lat": la, "lon": lo,
                   "distance_km": d} for i, n, a, la, lo, d in nearest(lat, lon)],
    }

# ------------------------------- Админ: логин -------------------------------

@app.post("/api/admin/login")
async def admin_login(req: Request):
    body = await req.json()
    if body.get("password") != ADMIN_PASSWORD:
        raise HTTPException(401, "неверный пароль")
    resp = Response(content='{"ok": true}', media_type="application/json")
    resp.set_cookie("admin", ADMIN_COOKIE, httponly=True, samesite="lax")
    return resp

@app.post("/api/admin/logout")
async def admin_logout():
    resp = Response(content='{"ok": true}', media_type="application/json")
    resp.delete_cookie("admin")
    return resp

# ------------------------------- Админ: CRUD --------------------------------

@app.get("/api/admin/shops")
async def list_shops(req: Request):
    admin_ok(req)
    return [dict(zip(("id", "name", "address", "lat", "lon"), r))
            for r in db.execute("SELECT * FROM shops ORDER BY name").fetchall()]

@app.post("/api/admin/shops")
async def add_shop(req: Request):
    admin_ok(req)
    b = await req.json()
    if not (b.get("name") and b.get("address")):
        raise HTTPException(400, "нужны name и address")
    cur = db.execute("INSERT INTO shops(name, address, lat, lon) VALUES (?, ?, ?, ?)",
                     (b["name"].strip(), b["address"].strip(),
                      float(b["lat"]), float(b["lon"])))
    db.commit()
    return {"id": cur.lastrowid}

@app.patch("/api/admin/shops/{shop_id}")
async def edit_shop(shop_id: int, req: Request):
    admin_ok(req)
    b = await req.json()
    if not (b.get("name") and b.get("address")):
        raise HTTPException(400, "нужны name и address")
    db.execute("UPDATE shops SET name=?, address=?, lat=?, lon=? WHERE id=?",
               (b["name"].strip(), b["address"].strip(),
                float(b["lat"]), float(b["lon"]), shop_id))
    db.commit()
    return {"ok": True}

@app.delete("/api/admin/shops/{shop_id}")
async def delete_shop(shop_id: int, req: Request):
    admin_ok(req)
    db.execute("DELETE FROM shops WHERE id=?", (shop_id,))
    db.commit()
    return {"ok": True}

# ------------------------------- Импорт CSV ---------------------------------

COLUMNS = {"название": "name", "имя": "name", "name": "name",
           "адрес": "address", "address": "address",
           "широта": "lat", "lat": "lat", "latitude": "lat",
           "долгота": "lon", "lon": "lon", "longitude": "lon"}
TITLES = {"name": "название", "address": "адрес", "lat": "широта", "lon": "долгота"}

def _num(s):
    return float(str(s).strip().replace(" ", "").replace(",", "."))

def validate_csv(raw: bytes):
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = raw.decode("cp1251", errors="replace")

    sample = text[:2048]
    if sample.count(";") >= sample.count("\t") and sample.count(";") > sample.count(","):
        delim = ";"
    elif sample.count("\t") > sample.count(","):
        delim = "\t"
    else:
        delim = ","
    reader = csv.DictReader(io.StringIO(text), delimiter=delim)

    header_map = {}
    for h in (reader.fieldnames or []):
        key = COLUMNS.get(str(h).strip().lower())
        if key and key not in header_map:
            header_map[key] = h
    if set(header_map) != {"name", "address", "lat", "lon"}:
        missing = [TITLES[k] for k in TITLES if k not in header_map]
        return [], ["Не найдены колонки: %s. Нужны: название, адрес, широта, долгота"
                    % ", ".join(missing)]

    rows, errors, seen = [], [], set()
    for row in reader:
        i = reader.line_num
        name = (row.get(header_map["name"]) or "").strip()
        address = (row.get(header_map["address"]) or "").strip()
        raw_lat = row.get(header_map["lat"]) or ""
        raw_lon = row.get(header_map["lon"]) or ""
        try:
            lat, lon = _num(raw_lat), _num(raw_lon)
        except ValueError:
            errors.append("строка %d: широта/долгота не число — «%s», «%s»"
                          % (i, raw_lat.strip(), raw_lon.strip()))
            continue
        if not name or not address:
            errors.append("строка %d: пустое название или адрес" % i)
            continue
        if not (-90 <= lat <= 90 and -180 <= lon <= 180):
            errors.append("строка %d: координаты вне диапазона (широта %s, долгота %s)"
                          % (i, lat, lon))
            continue
        key = (round(lat, 5), round(lon, 5), name.lower())
        if key in seen:
            errors.append("строка %d: дубликат внутри файла — %s" % (i, name))
            continue
        seen.add(key)
        rows.append((name, address, lat, lon))
    return rows, errors

@app.post("/api/admin/import")
async def import_csv(req: Request, file: UploadFile = File(...),
                     replace: bool = Form(False)):
    admin_ok(req)
    raw = await file.read()
    if len(raw) > 2 * 1024 * 1024:
        raise HTTPException(400, "файл больше 2 МБ")
    rows, errors = validate_csv(raw)
    if not rows:
        raise HTTPException(400, "; ".join(errors) or "файл пуст или не содержит валидных строк")
    if replace:
        db.execute("DELETE FROM shops")
    inserted = 0
    for name, address, lat, lon in rows:
        exists = db.execute(
            "SELECT 1 FROM shops WHERE name=? AND address=? "
            "AND ABS(lat-?)<0.00001 AND ABS(lon-?)<0.00001",
            (name, address, lat, lon)).fetchone()
        if not exists:
            db.execute("INSERT INTO shops(name, address, lat, lon) VALUES (?, ?, ?, ?)",
                       (name, address, lat, lon))
            inserted += 1
    db.commit()
    return {"imported": inserted, "skipped": len(errors), "errors": errors}

# ------------------------------- Экспорт CSV --------------------------------

@app.get("/api/admin/export")
async def export_csv(req: Request):
    admin_ok(req)
    rows = db.execute("SELECT name, address, lat, lon FROM shops ORDER BY name").fetchall()
    buf = io.StringIO()
    writer = csv.writer(buf, delimiter=";")
    writer.writerow(["название", "адрес", "широта", "долгота"])
    for name, address, lat, lon in rows:
        writer.writerow([name, address,
                         "%.6f" % lat, "%.6f" % lon])
    return Response(
        content=buf.getvalue().encode("utf-8-sig"),  # BOM — чтобы Excel открыл кириллицу
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="shops_backup.csv"'})

# ------------------------------- Вебхук бота --------------------------------

def find_first(obj, keys):
    """Рекурсивно ищет первый словарь, содержащий все перечисленные ключи.
    Устойчиво к изменениям структуры события на стороне MAX."""
    if isinstance(obj, dict):
        if all(k in obj for k in keys):
            return obj
        for v in obj.values():
            found = find_first(v, keys)
            if found:
                return found
    elif isinstance(obj, list):
        for v in obj:
            found = find_first(v, keys)
            if found:
                return found
    return None

@app.post("/webhook")
async def webhook(req: Request):
    if WEBHOOK_SECRET and req.headers.get("X-Max-Bot-Api-Secret") != WEBHOOK_SECRET:
        raise HTTPException(403, "неверный секрет вебхука")
    upd = await req.json()
    if upd.get("update_type") not in (None, "message_created"):
        return {"ok": True}
    loc = find_first(upd, ("latitude", "longitude"))
    chat = find_first(upd, ("chat_id",))
    if not loc or not chat:
        return {"ok": True}
    lat, lon = float(loc["latitude"]), float(loc["longitude"])
    chat_id = chat["chat_id"]
    items = nearest(lat, lon, 5)
    if not items:
        text = "В базе пока нет торговых точек. Обратитесь к администратору."
    else:
        lines = ["**%s** — %s (%s км)\n[Проложить маршрут](https://yandex.ru/maps/?rtext=%s,%s~%s,%s&rtt=auto)"
                 % (n, a, d, lat, lon, la, lo) for _i, n, a, la, lo, d in items]
        text = "Ближайшие точки:\n\n" + "\n\n".join(lines)
    async with httpx.AsyncClient() as c:
        await c.post(f"{API_URL}/messages", params={"chat_id": chat_id},
                     headers={"Authorization": BOT_TOKEN,
                              "Content-Type": "application/json"},
                     json={"text": text[:4000], "format": "markdown"})
    return {"ok": True}

# ------------------------------- Страницы -----------------------------------

@app.get("/")
async def root():
    return RedirectResponse("/app")

@app.get("/app")
async def mini_app():
    return FileResponse(os.path.join(BASE_DIR, "static", "index.html"))

@app.get("/admin")
async def admin_page():
    return FileResponse(os.path.join(BASE_DIR, "static", "admin.html"))

if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=8000)
