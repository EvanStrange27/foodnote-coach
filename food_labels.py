"""配对设备的包装营养表、原表裁图和训记食物绑定。"""

import base64
import hashlib
import json
import math
import os
from pathlib import Path
import re
import tempfile
import unicodedata
from uuid import UUID

from xunji import PRIVATE, XunjiError, encode


def schema(db):
    db.executescript("""
        CREATE TABLE IF NOT EXISTS food_labels (
          id TEXT PRIMARY KEY, revision INTEGER NOT NULL, body TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS food_label_deletions (id TEXT PRIMARY KEY);
        CREATE TABLE IF NOT EXISTS label_images (digest TEXT PRIMARY KEY, jpeg BLOB NOT NULL);
        CREATE TABLE IF NOT EXISTS label_bindings (
          owner TEXT NOT NULL, label_id TEXT NOT NULL, food TEXT NOT NULL, PRIMARY KEY(owner,label_id));
    """)


def valid_number(value, *, positive=False):
    return type(value) in (int, float) and math.isfinite(value) and (value > 0 if positive else value >= 0)


def per100(label):
    mass = label["basisAmount"] if label["basis"] == "grams" else label.get("basisGrams")
    values = label["values"]
    if not label.get("basisKnown") or not valid_number(mass, positive=True) or not all(valid_number(values.get(k)) for k in ("energy", "protein", "carb", "fat")):
        return None
    factor = 100 / mass
    return {"cal": values["energy"] * factor / (4.184 if label["energyUnit"] == "kJ" else 1),
            **{k: values[k] * factor for k in ("protein", "fat", "carb")}}


def measures(label):
    result = {"克": 1}
    result.update({u["name"]: u["grams"] for u in label["measures"]})
    if label["basis"] != "grams" and label.get("basisGrams") and label.get("basisKnown"):
        unit = "毫升" if label["basis"] == "ml" else "份"
        result.setdefault(unit, label["basisGrams"] / label["basisAmount"])
    return result


def validate(label):
    if not isinstance(label, dict) or not isinstance(label.get("id"), str):
        raise ValueError("标签格式无效")
    uid = str(UUID(label["id"]))
    revision = label["revision"]
    if (type(revision) is not int or not 0 < revision < 2**63 or not isinstance(label.get("name"), str)
            or len(label["name"]) > 500 or label.get("basis") not in ("grams", "ml", "serving")
            or type(label.get("basisKnown")) is not bool or label.get("energyUnit") not in ("kJ", "kcal")
            or not valid_number(label.get("basisAmount"), positive=True)
            or (label.get("basisGrams") is not None and not valid_number(label["basisGrams"], positive=True))):
        raise ValueError("营养表头有误")
    values, units = label.get("values"), label.get("measures")
    if (not isinstance(values, dict) or not set(values) <= {"energy","protein","fat","carb","sugar","sodium","fiber","saturatedFat","transFat"}
            or not all(valid_number(v) for v in values.values()) or not isinstance(units, list) or len(units) > 64):
        raise ValueError("营养表或单位无效")
    seen = {"g", "克"}
    for unit in units:
        name = unit["name"]
        if not isinstance(name, str) or not 0 < len(name) <= 80 or name in seen or not valid_number(unit["grams"], positive=True):
            raise ValueError("份量换算无效")
        seen.add(name)
    rows = label.get("rows") or []
    if not isinstance(rows, list) or len(rows) > 75:
        raise ValueError("标签行数无效")
    for row in rows:
        if (not isinstance(row, dict) or not isinstance(row.get("name"), str) or len(row["name"]) > 200
                or any(row.get(k) is not None and not valid_number(row[k]) for k in ("amount", "nrv"))):
            raise ValueError("标签行无效")
    aliases = label.get("aliases", [])
    if not isinstance(aliases, list) or not all(isinstance(name, str) and len(name) <= 500 for name in aliases):
        raise ValueError("标签别名无效")
    return uid


def catalog_to_wire(food):
    def packed(obj):
        return base64.b64encode(encode(obj).encode()).decode("ascii")
    return {"id": food["uniquekey"], "name": food["name"], "nutrition": {k: food["ntr"][k] for k in ("cal","protein","fat","carb")},
            "ntr": packed(food["ntr"]), "units": packed(food.get("units") or [])}


def binding(db, owner, uid):
    row = db.execute("SELECT food FROM label_bindings WHERE owner=? AND label_id=?", (owner, uid)).fetchone()
    return json.loads(row[0]) if row else None


def keep_binding(db, owner, uid, food):
    if (not isinstance(food, dict) or not isinstance(food.get("name"), str) or not food["name"]
            or not isinstance(food.get("uniquekey"), str) or not food["uniquekey"]
            or not isinstance(food.get("ntr"), dict) or not all(valid_number(food["ntr"].get(k)) for k in ("cal","protein","fat","carb"))):
        raise ValueError("自定义食物回执有误")
    db.execute("INSERT OR REPLACE INTO label_bindings VALUES(?,?,?)", (owner, uid, encode(food)))


def require_pair(db, digest):
    if not db.execute("SELECT 1 FROM health_device WHERE slot=1 AND token_hash=?", (digest,)).fetchone():
        raise PermissionError


def receive(db, digest, packet):
    if isinstance(packet, dict) and set(packet) == {"delete"}:
        uid = str(UUID(packet["delete"]))
        with db:
            db.execute("BEGIN IMMEDIATE")
            require_pair(db, digest)
            db.execute("INSERT OR IGNORE INTO food_label_deletions VALUES(?)", (uid,))
            db.execute("DELETE FROM food_labels WHERE id=?", (uid,))
        return {"id": uid, "deleted": True}
    label = packet["label"]
    uid = validate(label)
    owner, wire = packet.get("owner"), packet.get("food")
    if owner is not None and not re.fullmatch("[a-f0-9]{64}", owner):
        raise ValueError("标签账号无效")
    image_hash = label.get("cropHash")
    crop = None
    if image_hash is not None or packet.get("crop") is not None:
        crop = base64.b64decode(packet["crop"], validate=True)
        if (not crop.startswith(b"\xff\xd8") or len(crop) > 9_000_000 or hashlib.sha256(crop).hexdigest() != image_hash):
            raise ValueError("标签裁图校验失败")
    with db:
        db.execute("BEGIN IMMEDIATE")
        require_pair(db, digest)
        if db.execute("SELECT 1 FROM food_label_deletions WHERE id=?", (uid,)).fetchone():
            return {"id": uid, "deleted": True}
        if crop:
            db.execute("INSERT OR IGNORE INTO label_images VALUES(?,?)", (image_hash, crop))
        db.execute("""INSERT INTO food_labels VALUES(?,?,?) ON CONFLICT(id) DO UPDATE
                      SET revision=excluded.revision,body=excluded.body WHERE excluded.revision>food_labels.revision""",
                   (uid, label["revision"], encode(label)))
        if wire is not None:
            if not owner:
                raise ValueError("缺少绑定账号")
            food = {"name": wire["name"], "uniquekey": wire["id"],
                    "ntr": json.loads(base64.b64decode(wire["ntr"], validate=True)),
                    "units": json.loads(base64.b64decode(wire["units"], validate=True))}
            keep_binding(db, owner, uid, food)
        version = db.execute("SELECT revision FROM food_labels WHERE id=?", (uid,)).fetchone()[0]
        known = binding(db, owner, uid) if owner else None
    return {"id": uid, "revision": version, "food": catalog_to_wire(known) if known else None}


def image_path(db, digest, folder=None):
    if not digest:
        return None
    if not re.fullmatch("[a-f0-9]{64}", digest):
        raise ValueError("图片标识有误")
    folder = folder or PRIVATE / "food-labels"
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = folder / (digest + ".jpg")
    if path.exists() and hashlib.sha256(path.read_bytes()).hexdigest() == digest:
        return str(path)
    row = db.execute("SELECT jpeg FROM label_images WHERE digest=?", (digest,)).fetchone()
    if row is None or hashlib.sha256(row[0]).hexdigest() != digest:
        raise XunjiError("标签裁图尚未同步")
    with tempfile.NamedTemporaryFile(dir=folder, delete=False) as fp:
        tmp = Path(fp.name)
        try:
            fp.write(row[0])
            fp.close()
            os.replace(tmp, path)
        finally:
            tmp.unlink(missing_ok=True)
    return str(path)


def search(db, query="", folder=None):
    def normalize(text):
        return "".join(c for c in unicodedata.normalize("NFKC", text).casefold() if c.isalnum())
    wanted = normalize(query)
    found = []
    for uid, record in db.execute("SELECT id,body FROM food_labels ORDER BY rowid DESC"):
        label = json.loads(record)
        names = [normalize(n) for n in [label["name"], *(label.get("aliases") or [])] if isinstance(n, str)]
        if wanted and wanted != normalize(uid) and not any(n and (wanted in n or n in wanted) for n in names):
            continue
        found.append({"id": uid, "名称": label["name"], "表头": [label["basisAmount"], label["basis"]] if label["basisKnown"] else None,
                      "原表": label.get("rows", []), "营养值": label["values"], "能量单位": label["energyUnit"], "每100克": per100(label),
                      "单位克重": measures(label), "裁图": image_path(db, label.get("cropHash"), folder)})
    return found


def draft_item(db, uid, quantity, unit, day, meal):
    uid = str(UUID(uid))
    row = db.execute("SELECT body FROM food_labels WHERE id=?", (uid,)).fetchone()
    if not row:
        raise XunjiError("未找到标签，请先用 labels 查找。")
    label = json.loads(row[0])
    ntr, options = per100(label), measures(label)
    if ntr is None or not label["name"].strip():
        raise XunjiError("请先在食记补全该标签的名称、表头和营养值。")
    unit = {"g":"克","ml":"毫升"}.get(unit, unit)
    qty = float(quantity)
    if unit not in options or not valid_number(qty, positive=True):
        raise XunjiError("请输入正数，并使用标签已确认的单位：" + "、".join(options))
    grams = qty * options[unit]
    units = [{"unit": k, "count": "1", "gram": g} for k,g in options.items() if k != "克"]
    food = {"name": label["name"], "uniquekey": uid, "units": units, "ntr": {**ntr, "foodpic":"", "foodUnit":units}}
    part = {**food, "date": day.isoformat(), "meal_type": meal, "amount": grams, "unit": "g"}
    portion = {k: v * grams / 100 for k,v in ntr.items()}
    preview = {"食物": food["name"], "营养来源": "包装营养表", "数量": qty, "单位": unit, "克数": grams, "每100克": ntr,
               "本份营养": {k:round(v,2) for k,v in portion.items()}, "裁图": image_path(db, label.get("cropHash"))}
    return part, preview, portion, food
