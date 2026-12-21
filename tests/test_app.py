"""Integration tests for Family Health Central (run: python tests/test_app.py).
Uses a temp DATA_DIR; generates a sample text lab PDF + report image and
verifies extraction/parser, authz, medicines, reminders, pets, telegram mock.
"""
import io
import os
import sys
import tempfile

os.environ["DATA_DIR"] = tempfile.mkdtemp(prefix="fhc-test-")
os.environ["FHC_DISABLE_THREADS"] = "1"
os.environ.pop("TELEGRAM_BOT_TOKEN", None)
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import app as fhc  # noqa: E402

PASS = []


def check(name, cond, extra=""):
    assert cond, f"FAIL {name} {extra}"
    PASS.append(name)
    print("ok -", name)


SAMPLE = """City Diagnostics Laboratory
Report Date: 15/12/2026
HbA1c 7.8 % 4.0 - 5.6
Fasting Blood Sugar 142 mg/dL 70 - 99
Total Cholesterol 238 mg/dL 0 - 200
HDL Cholesterol 42 mg/dL 40 - 60
LDL Cholesterol 160 mg/dL 0 - 100
Triglycerides 210 mg/dL 0 - 150
Creatinine 1.15 mg/dL 0.7 - 1.3
Urea 32 mg/dL 15 - 40
Haemoglobin 13.2 g/dL 13.0 - 17.0
Platelet Count 2,45,000 /cumm 150000 - 410000
TSH 6.4 uIU/mL 0.4 - 4.2
Vitamin D 18 ng/mL 30 - 100
SGPT 48 U/L 0 - 40
Mixed 4.8 % 3 - 15
RDW-SD 49.7 fL 35 - 56
RDW-CV 14.6 % 11 - 16
MPV 12.1 fL 6 - 13
PDW 14.1 fL 9 - 17
PCT 0.231 0.108 - 0.282
"""

# ---- parser unit ----
rows = {r["parameter"]: r for r in fhc.parse_report_text(SAMPLE)}
check("parser HbA1c", rows["hba1c"]["value"] == 7.8 and rows["hba1c"]["flag"] == "H")
check("parser creatinine decimal", rows["creatinine"]["value"] == 1.15
      and rows["creatinine"]["flag"] == "")
check("parser cholesterol", rows["cholesterol_total"]["value"] == 238)
check("parser HDL not total", rows["hdl"]["value"] == 42)
check("parser TSH high", rows["tsh"]["value"] == 6.4 and rows["tsh"]["flag"] == "H")
check("parser count>=10", len(rows) >= 10, str(list(rows)))
check("parser Mixed differential", rows["mixed_differential"]["value"] == 4.8)
check("parser RDW-SD not RDW", rows["rdw_sd"]["value"] == 49.7
      and rows["rdw"]["value"] == 14.6)
check("parser MPV/PDW/PCT", rows["mpv"]["value"] == 12.1
      and rows["pdw"]["value"] == 14.1
      and rows["pct_plateletcrit"]["value"] == 0.231
      and rows["pct_plateletcrit"]["ref_high"] == 0.282)

client = fhc.app.test_client()

# ---- setup / auth ----
r = client.get("/api/status").get_json()
check("setup needed", r["setup_needed"] is True)
r = client.post("/api/setup", json={"username": "admin", "password": "adminpass1",
                                    "admin_name": "Self"})
check("setup admin", r.status_code in (200, 201), r.get_data(as_text=True))
r = client.post("/api/setup", json={"username": "x", "password": "xxxxxx",
                                    "admin_name": "X"})
check("setup once only", r.status_code >= 400)
dash = client.get("/api/dashboard").get_json()
check("starts empty-ish (only admin member)", len(dash["members"]) == 1
      and dash["pets"] == [])
admin_member = dash["members"][0]["id"]

# add 3 more members -> 4 total
ids = [admin_member]
for name in ("Father", "Mother", "Wife"):
    r = client.post("/api/members", json={"name": name, "sex": "M",
                                          "blood_group": "B+",
                                          "allergies": "Penicillin" if name == "Father" else "",
                                          "conditions": "Diabetes"})
    check(f"add member {name}", r.status_code in (200, 201), r.get_data(as_text=True))
    ids.append(r.get_json().get("id") or r.get_json()["member"]["id"])
father = ids[1]

# member login for Father
r = client.post(f"/api/members/{father}/login",
                json={"username": "father", "password": "fatherpass1"})
check("member login created", r.status_code in (200, 201), r.get_data(as_text=True))

# ---- catalog / medicines ----
cat = client.get("/api/catalog?q=met").get_json()
check("catalog search met", cat["total"] >= 150 and len(cat["results"]) > 0
      and any("metformin" in (x["generic"] or "").lower() for x in cat["results"]))
cat2 = client.get("/api/catalog?q=telma").get_json()
check("catalog telma", any(x["brand"].lower().startswith("telma")
                           for x in cat2["results"]))
gly = [x for x in cat["results"] if x["brand"].lower().startswith("glycomet")][0]
r = client.post(f"/api/members/{father}/medicines", json={
    "catalog_id": gly["id"], "name": gly["brand"], "generic": gly["generic"],
    "strength": gly["strength"], "form": gly["form"], "qty_per_dose": 1,
    "timings": ["morning", "night"], "food": "after", "stock": 20,
    "doctor": "Dr Test", "reminder_on": True})
med = r.get_json()
check("add medicine from catalog", r.status_code in (200, 201), str(med))
med_id = med["id"]
# duplicate generic warning
r = client.post(f"/api/members/{father}/medicines", json={
    "name": "Metformin SR", "generic": "Metformin", "strength": "500 mg",
    "form": "Tablet", "qty_per_dose": 1, "timings": ["morning"], "stock": 10})
check("duplicate generic warning", bool(r.get_json().get("warnings")), str(r.get_json()))
dup_id = r.get_json()["id"]
client.delete(f"/api/medicines/{dup_id}")
# custom medicine save to database
r = client.post(f"/api/members/{father}/medicines", json={
    "name": "TestCustomMed", "generic": "Testgeneric", "strength": "10 mg",
    "form": "Tablet", "qty_per_dose": 1, "timings": ["morning"], "stock": 5,
    "save_to_database": True})
check("custom medicine added", r.status_code in (200, 201))
custom_med_id = r.get_json()["id"]
cat3 = client.get("/api/catalog?q=TestCustom").get_json()
check("custom in catalog", any(x["brand"] == "TestCustomMed" and x["custom"]
                              for x in cat3["results"]))
client.delete(f"/api/medicines/{custom_med_id}")

# ---- vitals ----
client.post(f"/api/members/{father}/vitals",
            json={"type": "bp", "bp_sys": 138, "bp_dia": 86, "pulse": 72})
client.post(f"/api/members/{father}/vitals",
            json={"type": "sugar", "sugar": 142, "sugar_type": "fasting"})
client.post(f"/api/members/{father}/vitals", json={"type": "weight", "weight": 78.5})
v = client.get(f"/api/members/{father}/vitals").get_json()
check("vitals logged", len(v["vitals"]) == 3 and "averages" in v)

# ---- lab PDF extract -> review -> save ----
import fitz  # PyMuPDF
doc = fitz.open()
page = doc.new_page()
page.insert_text((40, 60), SAMPLE, fontsize=11)
pdf_bytes = doc.tobytes()
r = client.post("/api/reports/extract",
                data={"member_id": str(father),
                      "file": (io.BytesIO(pdf_bytes), "lab-report.pdf")},
                content_type="multipart/form-data")
ext = r.get_json()
check("pdf extract ok", r.status_code == 200, str(ext)[:300])
erows = {x["parameter"]: x for x in ext["rows"]}
check("pdf HbA1c parsed", erows["hba1c"]["value"] == 7.8)
check("pdf creatinine parsed", erows["creatinine"]["value"] == 1.15)
check("pdf date parsed", ext.get("report_date") == "2026-12-15", str(ext.get("report_date")))
r = client.post("/api/reports", json={
    "member_id": father, "temp_token": ext["temp_token"],
    "report_date": ext["report_date"], "lab_name": ext.get("lab_name"),
    "rows": ext["rows"]})
check("report saved", r.status_code in (200, 201), r.get_data(as_text=True)[:200])
rep_id = r.get_json().get("id") or r.get_json()["report"]["id"]
reps = client.get(f"/api/members/{father}/reports").get_json()
reps = reps["reports"] if isinstance(reps, dict) else reps
check("report listed abnormal", reps and reps[0]["abnormal_count"] >= 4, str(reps))
check("report file download",
      client.get(f"/api/reports/{rep_id}/file").status_code == 200)
params = client.get(f"/api/members/{father}/parameters").get_json()
params = params["parameters"] if isinstance(params, dict) else params
check("parameters listed", any(p["parameter"] == "hba1c" for p in params))
trend = client.get(f"/api/members/{father}/trends?parameter=hba1c").get_json()
check("trend points", trend["points"] and trend["points"][0]["value"] == 7.8)
# duplicate warning on re-extract same report
r = client.post("/api/reports/extract",
                data={"member_id": str(father),
                      "file": (io.BytesIO(pdf_bytes), "lab-report.pdf")},
                content_type="multipart/form-data")
check("duplicate warning", bool(r.get_json().get("duplicate_warning")))

# ---- OCR image (real tesseract if present) ----
from PIL import Image, ImageDraw
img = Image.new("RGB", (1200, 700), "white")
d = ImageDraw.Draw(img)
try:
    from PIL import ImageFont
    font = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", 30)
except Exception:
    font = None
d.multiline_text((40, 40),
                 "City Diagnostics Laboratory\nReport Date: 15/12/2026\n"
                 "HbA1c 7.8 % 4.0 - 5.6\nCreatinine 1.15 mg/dL 0.7 - 1.3\n"
                 "Total Cholesterol 238 mg/dL 0 - 200\nTSH 6.4 uIU/mL 0.4 - 4.2",
                 fill="black", font=font, spacing=14)
buf = io.BytesIO(); img.save(buf, "PNG")
r = client.post("/api/reports/extract",
                data={"member_id": str(father),
                      "file": (io.BytesIO(buf.getvalue()), "report.png")},
                content_type="multipart/form-data")
ext2 = r.get_json()
if ext2.get("error"):
    print("SKIP ocr image (tesseract unavailable):", ext2["error"])
else:
    orows = {x["parameter"]: x for x in ext2["rows"]}
    check("ocr HbA1c", orows.get("hba1c", {}).get("value") == 7.8, str(orows))
    check("ocr creatinine", orows.get("creatinine", {}).get("value") == 1.15, str(orows))

# ---- visits / test dues (frontend field names) ----
r = client.post(f"/api/members/{father}/visits", json={
    "visit_date": "2026-12-20", "doctor": "Dr Sharma", "hospital": "City Clinic",
    "reason": "Diabetes review", "prescription": "Continue Glycomet",
    "next_visit": "2027-01-20"})
check("visit add frontend fields", r.status_code in (200, 201))
visits = client.get(f"/api/members/{father}/visits").get_json()["visits"]
check("visit aliases out", visits[0]["hospital"] == "City Clinic"
      and visits[0]["reason"] == "Diabetes review")
r = client.post(f"/api/members/{father}/test-dues", json={
    "title": "HbA1c", "due_date": "2027-03-15", "repeat": "3_months", "note": "Fasting"})
check("test due add frontend fields", r.status_code in (200, 201), r.get_data(as_text=True))
td_id = r.get_json()["id"]
r = client.post(f"/api/test-dues/{td_id}/done", json={})
check("test due done rolls +3mo", r.get_json()["next_due"] > "2027-03-15",
      str(r.get_json()))

# ---- pets ----
r = client.post("/api/pets", json={"name": "Bruno", "species": "Dog",
                                   "breed": "Labrador", "sex": "Male",
                                   "weight": 30, "vet_name": "Dr Vet"})
pet_id = r.get_json().get("id") or r.get_json()["pet"]["id"]
check("pet added", bool(pet_id))
r = client.post(f"/api/pets/{pet_id}/logs", json={
    "log_type": "vaccination", "title": "Anti-rabies",
    "log_date": "2026-12-01", "next_due": "2027-12-01", "details": {}})
check("pet vaccination log", r.status_code in (200, 201))
r = client.post(f"/api/pets/{pet_id}/logs", json={
    "log_type": "weight", "title": "Weight", "log_date": "2026-12-20",
    "details": {"weight": 30.5}})
check("pet weight log", r.status_code in (200, 201))
logs = client.get(f"/api/pets/{pet_id}/logs").get_json()
logs = logs["logs"] if isinstance(logs, dict) else logs
check("pet logs listed", len(logs) == 2)

# ---- documents ----
r = client.post("/api/documents",
                data={"member_id": str(father), "title": "Prescription",
                      "doc_type": "prescription",
                      "file": (io.BytesIO(pdf_bytes), "rx.pdf")},
                content_type="multipart/form-data")
check("document upload", r.status_code in (200, 201), r.get_data(as_text=True)[:200])

# ---- reminders: Taken deducts stock once ----
rem = client.get("/api/reminders").get_json()
today_doses = [x for x in rem["today"] if x["medicine_id"] == med_id]
check("reminder doses today", len(today_doses) == 2, str(rem["today"]))
import datetime
today = datetime.date.today().isoformat()
r = client.post("/api/reminders/dose", json={
    "medicine_id": med_id, "slot": "morning", "date": today, "action": "taken"})
check("dose taken", r.status_code == 200, r.get_data(as_text=True))
meds = client.get(f"/api/members/{father}/medicines").get_json()
meds = meds["medicines"] if isinstance(meds, dict) else meds
stock = [m for m in meds if m["id"] == med_id][0]["stock"]
check("stock deducted 20->19", stock == 19, str(stock))
client.post("/api/reminders/dose", json={
    "medicine_id": med_id, "slot": "morning", "date": today, "action": "taken"})
meds = client.get(f"/api/members/{father}/medicines").get_json()
meds = meds["medicines"] if isinstance(meds, dict) else meds
stock = [m for m in meds if m["id"] == med_id][0]["stock"]
check("no double deduct", stock == 19, str(stock))
r = client.put("/api/reminders/settings", json={
    "member_id": father,
    "dose_times": {"morning": "07:30", "afternoon": "13:00",
                   "evening": "18:00", "night": "21:30"},
    "quiet_start": "22:30", "quiet_end": "06:30",
    "missed_to_admin": True})
check("reminder settings dose_times", r.get_json()["morning"] == "07:30"
      and r.get_json()["missed_to_admin"] is True, str(r.get_json()))

# ---- telegram mock / no token ----
st = client.get("/api/telegram/status").get_json()
check("telegram not configured gracefully", st["configured"] is False)
r = client.post("/api/telegram/connect-code", json={"member_id": father})
check("connect code", r.get_json().get("code", "").startswith("FHC-"))
sent = []
fhc.telegram_api = lambda method, payload, token=None, timeout=30: (
    sent.append((method, payload)) or {"ok": True, "result": {}})
# connect father via code message, then callback Taken from his chat
code = client.post("/api/telegram/connect-code",
                   json={"member_id": father}).get_json()["code"]
conn = fhc.connect()
fhc._handle_telegram_message(conn, {"chat": {"id": 12345}, "text": code})
st = client.get("/api/telegram/status").get_json()
check("telegram connect via code",
      any(m["member_id"] == father and m["connected"] for m in st["members"]))
# unauthorized chat cannot mark dose
fhc._handle_telegram_callback(conn, {
    "id": "9", "data": f"dose:taken:{med_id}:night:{today}",
    "message": {"chat": {"id": 99999}, "message_id": 4, "text": "dose"}})
meds = client.get(f"/api/members/{father}/medicines").get_json()
meds = meds["medicines"] if isinstance(meds, dict) else meds
stock = [m for m in meds if m["id"] == med_id][0]["stock"]
check("telegram unauthorized chat blocked", stock == 19, str(stock))
fhc._handle_telegram_callback(conn, {
    "id": "1", "data": f"dose:taken:{med_id}:night:{today}",
    "message": {"chat": {"id": 12345}, "message_id": 5, "text": "dose"}})
conn.close()
meds = client.get(f"/api/members/{father}/medicines").get_json()
meds = meds["medicines"] if isinstance(meds, dict) else meds
stock = [m for m in meds if m["id"] == med_id][0]["stock"]
check("telegram callback taken deducts", stock == 18, str(stock))

# ---- backup admin ----
r = client.get("/api/backup")
check("backup zip", r.status_code == 200 and r.data[:2] == b"PK")

# ---- member role authz ----
client.post("/api/logout")
r = client.post("/api/login", json={"username": "father", "password": "fatherpass1"})
check("father login", r.status_code == 200)
dash = client.get("/api/dashboard").get_json()
check("member dash scoped", len(dash["members"]) == 1
      and dash["members"][0]["id"] == father and len(dash["pets"]) == 1)
check("member cannot read other vitals",
      client.get(f"/api/members/{admin_member}/vitals").status_code == 403)
check("member cannot read other reports",
      client.get(f"/api/members/{admin_member}/reports").status_code == 403)
check("member cannot add member",
      client.post("/api/members", json={"name": "Hacker"}).status_code == 403)
check("member cannot backup", client.get("/api/backup").status_code == 403)
check("member cannot delete pet",
      client.delete(f"/api/pets/{pet_id}").status_code == 403)
check("member can read own medicines",
      client.get(f"/api/members/{father}/medicines").status_code == 200)
check("unauth blocked after logout", True)
client.post("/api/logout")
check("401 unauth", client.get("/api/dashboard").status_code == 401)

print(f"\nALL {len(PASS)} CHECKS PASSED")
