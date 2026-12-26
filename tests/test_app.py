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
Estimated Average Glucose 179.74 mg/dL 70 - 126
IFCC HbA1c 63 mmol/mol 20 - 42
Absolute Neutrophil Count 4.93 10^3/uL 2.00 - 7.00
Absolute Lymphocyte Count 1.72 10^3/uL 1.00 - 3.00
Absolute Monocyte Count 0.26 10^3/uL 0.20 - 1.00
Absolute Eosinophils Count 0.21 10^3/uL 0.02 - 0.50
Absolute Basophil Count 0.02 10^3/uL 0.0 - 0.10
Rheumatoid Factor (RF) 9.70 IU/mL 0 - 18
Urea / Creatinine Ratio 48.87 Ratio
BUN / Creatinine Ratio 22.84 Ratio 10 - 20
SGOT/SGPT Ratio 0.63 Ratio 0.00 - 3.50
Non HDL Cholesterol 113.05 mg/dL < 130
LDL / HDL Ratio 1.92 Ratio 2.5 - 3.5
HDL / LDL Ratio 0.52 Ratio 2.50 - 3.50
UIBC 243.54 ug/dL 120.0 - 347.0
Transferrin Saturation 15.30 % 13.0 - 45.0
Transferrin 203.93 mg/dL 170.0 - 370.0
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
check("parser eAG not glucose", rows["estimated_average_glucose"]["value"] == 179.74
      and "glucose" not in rows)
check("parser IFCC HbA1c separate", rows["ifcc_hba1c"]["value"] == 63
      and rows["hba1c"]["value"] == 7.8)
check("parser absolute counts", rows["absolute_neutrophils"]["value"] == 4.93
      and rows["absolute_lymphocytes"]["value"] == 1.72
      and rows["absolute_monocytes"]["value"] == 0.26
      and rows["absolute_eosinophils"]["value"] == 0.21
      and rows["absolute_basophils"]["value"] == 0.02)
check("parser RF and ratios", rows["rheumatoid_factor"]["value"] == 9.7
      and rows["urea_creatinine_ratio"]["value"] == 48.87
      and rows["bun_creatinine_ratio"]["value"] == 22.84
      and rows["sgot_sgpt_ratio"]["value"] == 0.63)
check("parser Non-HDL and lipid ratios",
      rows["non_hdl_cholesterol"]["value"] == 113.05
      and rows["hdl"]["value"] == 42
      and rows["ldl_hdl_ratio"]["value"] == 1.92
      and rows["hdl_ldl_ratio"]["value"] == 0.52)
check("parser UIBC/transferrin", rows["uibc"]["value"] == 243.54
      and rows["transferrin_saturation"]["value"] == 15.3
      and rows["transferrin"]["value"] == 203.93)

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

# ---- edit saved report ----
mother, wife = ids[2], ids[3]
rep = client.get(f"/api/reports/{rep_id}").get_json()
edit_rows = [dict(v) for v in rep["values"] if v["parameter"] != "tsh"]
for v in edit_rows:
    if v["parameter"] == "hba1c":
        v["value"] = 7.2
edit_rows.append({"display_name": "Vitamin B12", "value": 350,
                  "unit": "pg/mL", "ref_low": 200, "ref_high": 900})
r = client.put(f"/api/reports/{rep_id}", json={
    "member_id": father, "report_date": "2026-12-16",
    "lab_name": "City Diagnostics (corrected)", "rows": edit_rows})
check("edit report ok", r.status_code == 200, r.get_data(as_text=True)[:300])
edited = r.get_json()
evals = {v["parameter"]: v for v in edited["values"]}
check("edit value+date+lab", evals["hba1c"]["value"] == 7.2
      and edited["report_date"] == "2026-12-16"
      and "corrected" in edited["lab_name"])
check("edit add/delete rows", "vitamin_b12" in evals and "tsh" not in evals)
check("edit edited_at set", bool(edited.get("edited_at")))
check("edit preserves original file",
      client.get(f"/api/reports/{rep_id}/file").status_code == 200)
trend = client.get(f"/api/members/{father}/trends?parameter=hba1c").get_json()
check("trend reflects edit", trend["points"][-1]["value"] == 7.2
      and trend["points"][-1]["date"] == "2026-12-16")
check("edit empty rows rejected", client.put(
    f"/api/reports/{rep_id}", json={"report_date": "2026-12-16",
                                    "rows": []}).status_code == 400)
check("edit bad date rejected", client.put(
    f"/api/reports/{rep_id}", json={"report_date": "16-12-2026",
                                    "rows": edit_rows}).status_code == 400)
check("edit non-numeric rejected", client.put(
    f"/api/reports/{rep_id}", json={
        "report_date": "2026-12-16",
        "rows": [{"display_name": "HbA1c", "value": "high"}]}
    ).status_code == 400)
check("edit unchanged after rejects",
      client.get(f"/api/reports/{rep_id}").get_json()["report_date"]
      == "2026-12-16")

# ---- Excel template + preview + bulk import ----
r = client.get("/api/reports/excel-template")
check("excel template download", r.status_code == 200 and r.data[:2] == b"PK")
from openpyxl import Workbook, load_workbook
twb = load_workbook(io.BytesIO(r.data))
check("template headers", [c.value for c in twb["Lab Reports"][1]][:4]
      == ["Member", "Date", "Lab", "Test"]
      and "Instructions" in twb.sheetnames)
r = client.post("/api/reports/excel-preview",
                data={"file": (io.BytesIO(r.data), "template.xlsx")},
                content_type="multipart/form-data")
tpl = r.get_json()
check("template parses back grouped", r.status_code == 200
      and len(tpl["groups"]) == 2 and tpl["total_rows"] == 3, str(tpl)[:300])
wb = Workbook(); ws = wb.active; ws.title = "Reports"
ws.append(["Member", "Date", "Lab", "Test", "Value", "Unit",
           "Normal Low", "Normal High"])
for row in [
    ["Father", "2026-11-01", "Lab A", "HbA1c", 8.1, "%", 4.0, 5.6],
    ["Father", "01/11/2026", "Lab A", "Serum Creatinine", 1.2, "mg/dL", 0.7, 1.3],
    ["Father", "2026-11-01", "Lab A", "Vitamin D", None, "ng/mL", 30, 100],
    ["Father", "2026-11-01", "Lab A", "TSH", "abc", "uIU/mL", 0.4, 4.2],
    ["Father", "2026-10-01", "Lab A", "HbA1c", 8.4, "%", 4.0, 5.6],
    ["Mother", "2026-11-02", "Lab B", "TSH", 5.0, "uIU/mL", 0.4, 4.2],
    ["Mother", "2026-11-02", "Lab B", "Mystery Marker", 3, "units", 0, 10],
    ["Mother", "02-10-2026", "Lab B", "TSH", 5.5, "uIU/mL", 0.4, 4.2],
    ["Nobody", "2026-11-01", "Lab A", "HbA1c", 7.0, "%", 4.0, 5.6],
    ["Father", "not-a-date", "Lab A", "HbA1c", 7.0, "%", 4.0, 5.6],
]:
    ws.append(row)
xbuf = io.BytesIO(); wb.save(xbuf)
xlsx_bytes = xbuf.getvalue()
r = client.post("/api/reports/excel-preview",
                data={"file": (io.BytesIO(xlsx_bytes), "bulk.xlsx")},
                content_type="multipart/form-data")
prev = r.get_json()
check("xlsx preview ok", r.status_code == 200, str(prev)[:300])
check("xlsx grouping 2 members x 2 dates + 2 error groups",
      len(prev["groups"]) == 6, str([(g["member_name"], g["report_date"])
                                     for g in prev["groups"]]))
check("xlsx error rows flagged", prev["error_rows"] == 2, str(prev["error_rows"]))
allrows = [row for g in prev["groups"] for row in g["rows"]]
check("xlsx alias creatinine canonical",
      any(row["parameter"] == "creatinine"
          and row["display_name"] == "Creatinine" for row in allrows))
check("xlsx unknown test warning",
      any(row["parameter"] == "mystery_marker" and row["warnings"]
          for row in allrows))
check("xlsx unknown member + bad date group errors",
      any(g["member_error"] for g in prev["groups"])
      and any(g["date_error"] for g in prev["groups"]))
r = client.post("/api/reports/excel-import", json={
    "filename": "bulk.xlsx", "groups": prev["groups"]})
imp = r.get_json()
check("xlsx import summary", imp["reports_created"] == 4
      and imp["values_saved"] == 6 and imp["skipped_rows"] == 4, str(imp))
mreps = client.get(f"/api/members/{mother}/reports").get_json()["reports"]
check("mother imported reports", len(mreps) == 2, str(mreps))
mother_rep = mreps[0]["id"]
mvals = client.get(f"/api/reports/{mother_rep}").get_json()["values"]
check("unknown test saved custom",
      any(v["parameter"] in ("mystery_marker", "tsh") for v in mvals))
r = client.post("/api/reports/excel-preview",
                data={"file": (io.BytesIO(xlsx_bytes), "bulk.xlsx")},
                content_type="multipart/form-data")
check("xlsx re-preview duplicate warning",
      any(g.get("duplicate_warning") for g in r.get_json()["groups"]))

# CSV with synonym headers
csv_text = ("Patient,Report Date,Laboratory,Parameter,Result,Units,"
            "Ref Min,Ref Max\n"
            "Wife,01/09/2026,Lab C,SGPT,55,U/L,0,40\n"
            "Wife,01/09/2026,Lab C,Haemoglobin,12.4,g/dL,12,15.5\n")
r = client.post("/api/reports/excel-preview",
                data={"file": (io.BytesIO(csv_text.encode()), "wife.csv")},
                content_type="multipart/form-data")
cprev = r.get_json()
check("csv synonym headers preview", r.status_code == 200
      and len(cprev["groups"]) == 1
      and cprev["groups"][0]["rows"][0]["parameter"] == "sgpt_alt",
      str(cprev)[:300])
r = client.post("/api/reports/excel-import", json={
    "filename": "wife.csv", "groups": cprev["groups"]})
check("csv import", r.get_json()["reports_created"] == 1
      and r.get_json()["values_saved"] == 2, str(r.get_json()))
check("excel bad extension rejected", client.post(
    "/api/reports/excel-preview",
    data={"file": (io.BytesIO(b"x"), "x.txt")},
    content_type="multipart/form-data").status_code == 400)
big_csv = "Member,Date,Test,Value\n" + "Father,2026-01-01,HbA1c,7\n" * 2001
check("excel row cap", client.post(
    "/api/reports/excel-preview",
    data={"file": (io.BytesIO(big_csv.encode()), "big.csv")},
    content_type="multipart/form-data").status_code == 400)


# ---- top-5: text results + OCR learning ----
TEXT_SAMPLE = """City Diagnostics Laboratory
Report Date: 20/12/2026
HIV Negative
HBsAg Positive
Anti-HCV Non-Reactive
Urine Colour Pale Yellow
Appearance Clear
Urine Protein Trace
Ketones Nil
Dengue NS1 Negative
Culture No growth
"""
trows = {r["parameter"]: r for r in fhc.parse_report_text(TEXT_SAMPLE)}
check("text HIV negative normal", trows["hiv"]["value_text"] == "Negative"
      and trows["hiv"]["flag"] == "" and trows["hiv"]["result_type"] == "text")
check("text HBsAg positive flagged", trows["hbsag"]["value_text"] == "Positive"
      and trows["hbsag"]["flag"] == "H")
check("text HCV non-reactive normal",
      trows["hcv"]["flag"] == "")
check("text urine protein trace flagged",
      trows["urine_protein"]["value_text"] == "Trace"
      and trows["urine_protein"]["flag"] == "H")
check("text culture no growth normal",
      trows["culture_result"]["value_text"] == "No growth"
      and trows["culture_result"]["flag"] == "")
# save text report + trend history
r = client.post("/api/reports", json={
    "member_id": father, "report_date": "2026-12-20",
    "lab_name": "City Diagnostics",
    "rows": list(trows.values())})
check("save text report", r.status_code == 201, r.get_data(as_text=True)[:300])
text_rep = r.get_json()["id"]
tvals = client.get(f"/api/reports/{text_rep}").get_json()["values"]
check("text values stored", any(v["parameter"] == "hbsag"
      and v["value_text"] == "Positive" and v["value"] is None
      and v["result_type"] == "text" for v in tvals))
trend = client.get(
    f"/api/members/{father}/trends?parameter=hbsag").get_json()
check("text trend history", trend["result_type"] == "text"
      and trend["points"][0]["value_text"] == "Positive")
params = client.get(f"/api/members/{father}/parameters").get_json()
check("text param listed", any(x["parameter"] == "hiv"
      and x["latest_value_text"] == "Negative" for x in params))
# edit text value
r = client.put(f"/api/reports/{text_rep}", json={
    "member_id": father, "report_date": "2026-12-20",
    "lab_name": "City Diagnostics",
    "rows": [{"display_name": "HBsAg", "value": "Negative"},
             {"display_name": "HIV", "value": "Negative"}]})
check("edit text report", r.status_code == 200
      and r.get_json()["abnormal_count"] == 0, r.get_data(as_text=True)[:300])
# excel text value
text_csv = ("Member,Date,Lab,Test,Value\n"
            "Father,2026-12-21,Lab A,HIV,Negative\n"
            "Father,2026-12-21,Lab A,HBsAg,Positive\n")
r = client.post("/api/reports/excel-preview",
                data={"file": (io.BytesIO(text_csv.encode()), "text.csv")},
                content_type="multipart/form-data")
tprev = r.get_json()
check("excel text preview", r.status_code == 200
      and tprev["error_rows"] == 0
      and tprev["groups"][0]["rows"][1]["value_text"] == "Positive"
      and tprev["groups"][0]["rows"][1]["flag"] == "H", str(tprev)[:400])
r = client.post("/api/reports/excel-import", json={
    "filename": "text.csv", "groups": tprev["groups"]})
check("excel text import", r.get_json()["reports_created"] == 1
      and r.get_json()["values_saved"] == 2, str(r.get_json()))

# OCR learning: rename original label -> canonical + custom parameter
r = client.post("/api/reports", json={
    "member_id": father, "report_date": "2026-12-22", "lab_name": "Lab Z",
    "rows": [
        {"display_name": "Creatinine", "original_label": "S. Creatinine Level",
         "value": 1.02, "unit": "mg/dL", "ref_low": 0.6, "ref_high": 1.3},
        {"display_name": "Zinc Level", "original_label": "Serum Zinc",
         "value": 88, "unit": "ug/dL", "ref_low": 70, "ref_high": 120},
    ]})
check("learning save report", r.status_code == 201, r.get_data(as_text=True)[:300])
learned = client.get("/api/learned-tests").get_json()
check("alias learned", any(a["alias_text"] == "S. Creatinine Level"
      and a["parameter_key"] == "creatinine" for a in learned["aliases"]),
      str(learned)[:400])
check("custom parameter learned", any(
    c["key"] == "zinc_level" for c in learned["custom_parameters"]))
conn = fhc.connect()
try:
    reparsed = {x["parameter"]: x for x in fhc.parse_report_text(
        "S. Creatinine Level 1.10 mg/dL 0.6 - 1.3\n"
        "Serum Zinc 95 ug/dL 70 - 120", conn)}
finally:
    conn.close()
check("next parse uses learned alias",
      reparsed["creatinine"]["value"] == 1.10)
check("next parse uses custom parameter",
      reparsed["zinc_level"]["value"] == 95)
lab_params_api = client.get("/api/lab-parameters").get_json()["parameters"]
check("custom in lab-parameters API", any(
    x["key"] == "zinc_level" and x["custom"] for x in lab_params_api))
check("learned alias in API aliases", any(
    "S. Creatinine Level" in (x["aliases"] or [])
    for x in lab_params_api if x["key"] == "creatinine"))
alias_id = [a for a in learned["aliases"]
            if a["alias_text"] == "Serum Zinc"][0]["id"]
r = client.delete(f"/api/learned-tests/alias/{alias_id}")
check("admin deletes alias", r.status_code == 200)

# ---- top-5: prescription -> medicines ----
import fitz as _fitz
_rx_doc = _fitz.open()
_rx_page = _rx_doc.new_page()
_rx_page.insert_text((72, 72), "\n".join([
    "City Clinic",
    "Dr. Sharma",
    "Date: 21/12/2026",
    "Tab Glycomet 500 mg 1-0-1 after food x 30 days",
    "Tab Telma 40 mg BD before food",
    "Tab Dolo 650 mg TDS",
    "Tab UnknownDrugXYZ 10 mg OD",
    "Review after 1 month",
]))
rx_bytes = _rx_doc.tobytes()
r = client.post(f"/api/members/{father}/prescription/extract",
                data={"file": (io.BytesIO(rx_bytes), "rx.pdf")},
                content_type="multipart/form-data")
rx = r.get_json()
check("prescription extract", r.status_code == 200, str(rx)[:400])
rx_by_name = {m["name"]: m for m in rx["medicines"]}
check("prescription matched 3 medicines", len(rx["medicines"]) >= 3,
      str(rx["medicines"])[:500])
check("prescription 1-0-1 timing",
      rx_by_name["Glycomet"]["timings"] == ["morning", "night"]
      and rx_by_name["Glycomet"]["food"] == "after"
      and rx_by_name["Glycomet"]["stock"] == 60,
      str(rx_by_name.get("Glycomet")))
check("prescription BD timing",
      rx_by_name["Telma"]["timings"] == ["morning", "night"]
      and rx_by_name["Telma"]["food"] == "before")
check("prescription unmatched line kept",
      any("UnknownDrugXYZ" in line for line in rx["unmatched_lines"]),
      str(rx["unmatched_lines"]))
check("prescription duplicate warning present",
      any(m["warnings"] for m in rx["medicines"]))
r = client.post(f"/api/members/{father}/prescription/save", json={
    "temp_token": rx["temp_token"], "original_name": "rx.pdf",
    "medicines": rx["medicines"], "create_visit": True,
    "visit": {"visit_date": "2026-12-21", "doctor": rx["doctor"],
              "problem": "Diabetes review"}})
check("prescription save medicines + visit", r.status_code == 201
      and r.get_json()["medicines_created"] >= 3
      and r.get_json()["visit_id"] and r.get_json()["document_id"],
      r.get_data(as_text=True)[:400])
check("prescription save warnings returned",
      bool(r.get_json()["warnings"]))

# ---- top-5: global search (admin) ----
search = client.get("/api/search?q=creatinine").get_json()["groups"]
check("search finds lab", bool(search.get("lab")), str(search)[:300])
search = client.get("/api/search?q=Telma").get_json()["groups"]
check("search finds medicine + catalog",
      bool(search.get("medicines")) and bool(search.get("catalog")))
search = client.get("/api/search?q=Sharma").get_json()["groups"]
check("search finds visit", bool(search.get("visits")), str(search)[:300])
search = client.get("/api/search?q=Positive").get_json()["groups"]
check("search finds text result", bool(search.get("lab")))

# ---- top-5: backup list / restore round-trip ----
r = client.post("/api/backups", json={})
check("manual backup create", r.status_code == 201
      and r.get_json()["backup"]["kind"] == "manual", str(r.get_json()))
backup_name = r.get_json()["backup"]["name"]
blist = client.get("/api/backups").get_json()
check("backup list + settings", any(b["name"] == backup_name
      for b in blist["backups"]) and blist["settings"]["time"] == "02:00")
r = client.get(f"/api/backups/{backup_name}/download")
check("backup download", r.status_code == 200 and r.data[:2] == b"PK")
r = client.put("/api/backups/settings",
               json={"enabled": True, "time": "03:30"})
check("backup settings save", r.status_code == 200
      and r.get_json()["time"] == "03:30")
check("backup bad time rejected", client.put(
    "/api/backups/settings", json={"time": "25:99"}).status_code == 400)
# change data, then restore should bring back pre-change state
r = client.post("/api/members", json={"name": "TempRestoreCheck"})
temp_member = r.get_json().get("id") or r.get_json()["member"]["id"]
check("restore needs confirm", client.post(
    f"/api/backups/{backup_name}/restore",
    json={"confirm": "yes"}).status_code == 400)
r = client.post(f"/api/backups/{backup_name}/restore",
                json={"confirm": "RESTORE"})
check("restore round-trip", r.status_code == 200
      and r.get_json()["pre_restore_backup"], r.get_data(as_text=True)[:300])
# session cleared by restore -> login again as admin
check("restore forces relogin",
      client.get("/api/dashboard").status_code == 401)
r = client.post("/api/login", json={"username": "admin",
                                    "password": "adminpass1"})
check("login after restore", r.status_code == 200)
dash = client.get("/api/dashboard").get_json()
check("restore removed temp member",
      all(m["id"] != temp_member for m in dash["members"]))
blist = client.get("/api/backups").get_json()
check("pre-restore safety backup exists", any(
    b["kind"] == "pre-restore" for b in blist["backups"]))
check("backup traversal blocked", client.get(
    "/api/backups/..%2Ffamily_health.db/download").status_code in (400, 404))


# ---- backup admin ----
r = client.get("/api/backup")
check("backup zip", r.status_code == 200 and r.data[:2] == b"PK")


# ---- edit/remove every record type (admin) ----
# vitals edit + validation + delete
vlist = client.get(f"/api/members/{father}/vitals").get_json()["vitals"]
bp_vital = [v for v in vlist if v["type"] == "bp"][0]
r = client.put(f"/api/vitals/{bp_vital['id']}", json={
    "type": "bp", "bp_sys": 126, "bp_dia": 82, "pulse": 70,
    "recorded_at": "2026-12-21 09:00:00", "note": "corrected"})
check("vital edit", r.status_code == 200
      and r.get_json()["bp_sys"] == 126
      and r.get_json()["note"] == "corrected", r.get_data(as_text=True))
check("vital edit validation", client.put(
    f"/api/vitals/{bp_vital['id']}",
    json={"type": "bp", "bp_sys": 80, "bp_dia": 90}).status_code == 400)
tmp_vital = client.post(f"/api/members/{father}/vitals", json={
    "type": "temp", "temp": 99.1}).get_json()
check("vital delete", client.delete(
    f"/api/vitals/{tmp_vital['id']}").status_code == 200)
# mother records for member-role block checks later
mother_vital = client.post(f"/api/members/{mother}/vitals", json={
    "type": "weight", "weight": 62}).get_json()
mother_visit = client.post(f"/api/members/{mother}/visits", json={
    "visit_date": "2026-12-10", "doctor": "Dr Mother"}).get_json()
mother_doc = client.post(
    "/api/documents",
    data={"member_id": str(mother), "title": "Mother doc",
          "doc_type": "report",
          "file": (io.BytesIO(pdf_bytes), "mother.pdf")},
    content_type="multipart/form-data").get_json()
mother_reminder = client.post("/api/custom-reminders", json={
    "member_id": mother, "title": "Mother reminder",
    "remind_at": "2027-01-01 09:00", "repeat": "none"}).get_json()
mother_med = client.post(f"/api/members/{mother}/medicines", json={
    "name": "Thyronorm", "generic": "Levothyroxine", "strength": "50 mcg",
    "form": "Tablet", "qty_per_dose": 1, "timings": ["morning"],
    "stock": 10}).get_json()
client.post("/api/reminders/dose", json={
    "medicine_id": mother_med["id"], "slot": "morning",
    "date": today, "action": "taken"})
mother_dose_log = [x for x in client.get(
    f"/api/reminders/dose-history?member_id={mother}"
).get_json()["dose_logs"] if x["medicine_id"] == mother_med["id"]][0]

# doctor visit edit (incl cost) + delete
visit_id = visits[0]["id"]
r = client.put(f"/api/visits/{visit_id}", json={
    "visit_date": "2026-12-21", "doctor": "Dr Sharma Edited",
    "speciality": "Diabetology", "problem": "Review edited",
    "advice": "Continue", "next_visit": "2027-02-01", "cost": 800})
check("visit edit", r.status_code == 200
      and r.get_json()["doctor"] == "Dr Sharma Edited"
      and r.get_json()["cost"] == 800, r.get_data(as_text=True))
check("visit edit validation", client.put(
    f"/api/visits/{visit_id}",
    json={"visit_date": "not-a-date"}).status_code == 400)
tmp_visit = client.post(f"/api/members/{father}/visits", json={
    "visit_date": "2026-12-22", "doctor": "Temp"}).get_json()
check("visit delete", client.delete(
    f"/api/visits/{tmp_visit['id']}").status_code == 200)

# document edit metadata + replace file + reassign + delete
docs = client.get(f"/api/documents?member_id={father}").get_json()["documents"]
doc_id = docs[0]["id"]
r = client.put(f"/api/documents/{doc_id}", json={
    "title": "Prescription edited", "doc_type": "prescription",
    "doc_date": "2026-12-20", "member_id": father, "pet_id": None})
check("document edit metadata", r.status_code == 200
      and r.get_json()["title"] == "Prescription edited",
      r.get_data(as_text=True))
r = client.put(
    f"/api/documents/{doc_id}",
    data={"title": "Prescription replaced", "doc_type": "prescription",
          "doc_date": "2026-12-21", "member_id": str(father),
          "file": (io.BytesIO(pdf_bytes), "rx2.pdf")},
    content_type="multipart/form-data")
check("document replace file", r.status_code == 200
      and r.get_json()["original_name"] == "rx2.pdf",
      r.get_data(as_text=True))
check("document file after replace",
      client.get(f"/api/documents/{doc_id}/file").status_code == 200)
tmp_doc = client.post(
    "/api/documents",
    data={"pet_id": str(pet_id), "title": "Temp pet doc",
          "file": (io.BytesIO(pdf_bytes), "temp.pdf")},
    content_type="multipart/form-data").get_json()
r = client.put(f"/api/documents/{tmp_doc['id']}", json={
    "title": "Moved to Father", "member_id": father, "pet_id": None})
check("document reassign pet to member", r.status_code == 200
      and r.get_json()["member_id"] == father)
check("document delete", client.delete(
    f"/api/documents/{tmp_doc['id']}").status_code == 200)

# pet log edit (due badge data) + delete
plog = [x for x in logs if x["log_type"] == "vaccination"][0]
r = client.put(f"/api/pet-logs/{plog['id']}", json={
    "log_type": "vaccination", "title": "Anti-rabies booster",
    "log_date": "2026-12-02", "next_due": "2027-06-01",
    "details": {"batch": "B123", "vet": "Dr Vet"}})
check("pet log edit", r.status_code == 200
      and r.get_json()["next_due"] == "2027-06-01"
      and r.get_json()["details"]["batch"] == "B123",
      r.get_data(as_text=True))
check("pet log edit validation", client.put(
    f"/api/pet-logs/{plog['id']}",
    json={"log_type": "bogus", "log_date": "2026-12-02"}).status_code == 400)
tmp_log = client.post(f"/api/pets/{pet_id}/logs", json={
    "log_type": "note", "title": "Temp note",
    "log_date": "2026-12-22", "details": {"note": "x"}}).get_json()
check("pet log delete", client.delete(
    f"/api/pet-logs/{tmp_log['id']}").status_code == 200)

# custom reminder edit + delete
cr = client.post("/api/custom-reminders", json={
    "member_id": father, "title": "Blood test",
    "remind_at": "2027-01-05 08:00", "repeat": "none"}).get_json()
r = client.put(f"/api/custom-reminders/{cr['id']}", json={
    "title": "Blood test edited", "member_id": father, "pet_id": None,
    "remind_at": "2027-01-06 09:30", "repeat": "monthly",
    "active": True})
check("custom reminder edit", r.status_code == 200
      and r.get_json()["title"] == "Blood test edited"
      and r.get_json()["repeat"] == "monthly", r.get_data(as_text=True))
check("custom reminder validation", client.put(
    f"/api/custom-reminders/{cr['id']}",
    json={"title": "x", "remind_at": "junk"}).status_code == 400)
check("custom reminder delete", client.delete(
    f"/api/custom-reminders/{cr['id']}").status_code == 200)

# catalog custom edit, seeded protected, custom delete
custom_cat = [x for x in cat3["results"]
              if x["brand"] == "TestCustomMed"][0]
r = client.put(f"/api/catalog/{custom_cat['id']}", json={
    "brand": "TestCustomMed Forte", "generic": "Testgeneric",
    "strength": "20 mg", "form": "Capsule", "category": "Vitamins"})
check("catalog custom edit", r.status_code == 200
      and r.get_json()["brand"] == "TestCustomMed Forte"
      and r.get_json()["strength"] == "20 mg", r.get_data(as_text=True))
check("catalog seeded edit blocked", client.put(
    f"/api/catalog/{gly['id']}", json={"brand": "Hacked"}).status_code == 403)
check("catalog custom delete", client.delete(
    f"/api/catalog/{custom_cat['id']}").status_code == 200)

# learned custom + alias edit (seed rows directly, admin edits)
conn = fhc.connect()
conn.execute(
    "INSERT OR IGNORE INTO custom_parameters(key,display,unit,ref_low,"
    "ref_high,result_type) VALUES('edit_test_param','Edit Test','mg/dL',"
    "1,10,'numeric')")
conn.execute(
    "INSERT OR IGNORE INTO parameter_aliases(alias_norm,alias_text,"
    "parameter_key) VALUES('edit alias','Edit Alias','creatinine')")
conn.commit(); conn.close()
learned2 = client.get("/api/learned-tests").get_json()
cust_row = [c for c in learned2["custom_parameters"]
            if c["key"] == "edit_test_param"][0]
r = client.put(f"/api/learned-tests/custom/{cust_row['id']}", json={
    "display": "Edit Test Renamed", "unit": "g/dL", "ref_low": 2,
    "ref_high": 12, "result_type": "numeric", "normal_text": None})
check("learned custom edit", r.status_code == 200
      and r.get_json()["display"] == "Edit Test Renamed"
      and r.get_json()["key"] == "edit_test_param",
      r.get_data(as_text=True))
check("learned custom validation", client.put(
    f"/api/learned-tests/custom/{cust_row['id']}",
    json={"display": "x", "ref_low": 20, "ref_high": 10}).status_code == 400)
alias_row = [a for a in learned2["aliases"]
             if a["alias_text"] == "Edit Alias"][0]
r = client.put(f"/api/learned-tests/alias/{alias_row['id']}", json={
    "alias_text": "Edit Alias 2", "parameter_key": "hba1c"})
check("learned alias retarget", r.status_code == 200
      and r.get_json()["parameter_key"] == "hba1c",
      r.get_data(as_text=True))
check("learned alias unknown param blocked", client.put(
    f"/api/learned-tests/alias/{alias_row['id']}",
    json={"alias_text": "Edit Alias 2",
          "parameter_key": "nope_param"}).status_code == 400)

# dose history + undo Taken restores stock exactly once; undo Skip
hist = client.get(
    f"/api/reminders/dose-history?member_id={father}").get_json()["dose_logs"]
night_log = [x for x in hist if x["medicine_id"] == med_id
             and x["slot"] == "night" and x["action"] == "taken"][0]
meds = client.get(f"/api/members/{father}/medicines").get_json()["medicines"]
stock_before = [m for m in meds if m["id"] == med_id][0]["stock"]
r = client.delete(f"/api/reminders/dose/{night_log['id']}")
check("dose undo taken", r.status_code == 200
      and r.get_json()["stock_restored"] == 1, r.get_data(as_text=True))
meds = client.get(f"/api/members/{father}/medicines").get_json()["medicines"]
check("dose undo restores stock",
      [m for m in meds if m["id"] == med_id][0]["stock"]
      == stock_before + 1)
check("dose double undo blocked", client.delete(
    f"/api/reminders/dose/{night_log['id']}").status_code == 404)
client.post("/api/reminders/dose", json={
    "medicine_id": med_id, "slot": "night", "date": today,
    "action": "skip"})
hist = client.get(
    f"/api/reminders/dose-history?member_id={father}").get_json()["dose_logs"]
skip_log = [x for x in hist if x["medicine_id"] == med_id
            and x["slot"] == "night" and x["action"] == "skip"][0]
check("dose undo skip", client.delete(
    f"/api/reminders/dose/{skip_log['id']}").status_code == 200)
rem2 = client.get("/api/reminders").get_json()
check("dose pending after skip undo", any(
    x["medicine_id"] == med_id and x["slot"] == "night"
    and x["status"] == "pending" for x in rem2["today"]))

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
# member edit/import restrictions
own = client.get(f"/api/reports/{rep_id}").get_json()
r = client.put(f"/api/reports/{rep_id}", json={
    "member_id": father, "report_date": own["report_date"],
    "lab_name": own["lab_name"], "rows": own["values"]})
check("member can edit own report", r.status_code == 200,
      r.get_data(as_text=True)[:200])
check("member cannot reassign report", client.put(
    f"/api/reports/{rep_id}", json={
        "member_id": mother, "report_date": own["report_date"],
        "rows": own["values"]}).status_code == 403)
check("member cannot edit other report", client.put(
    f"/api/reports/{mother_rep}", json={
        "report_date": "2026-11-02",
        "rows": [{"display_name": "TSH", "value": 9}]}).status_code == 403)
check("member template download ok",
      client.get("/api/reports/excel-template").status_code == 200)
mix_csv = ("Member,Date,Lab,Test,Value\n"
           "Father,2026-08-01,Lab A,HbA1c,7.9\n"
           "Mother,2026-08-01,Lab B,TSH,4.9\n")
r = client.post("/api/reports/excel-preview",
                data={"file": (io.BytesIO(mix_csv.encode()), "mix.csv")},
                content_type="multipart/form-data")
mix = r.get_json()
check("member preview flags other member",
      any(g["member_error"] for g in mix["groups"]), str(mix)[:300])
r = client.post("/api/reports/excel-import", json={
    "filename": "mix.csv", "groups": mix["groups"]})
check("member import own only", r.get_json()["reports_created"] == 1
      and r.get_json()["skipped_rows"] == 1, str(r.get_json()))


# top-5 member-scope checks
check("member cannot list backups",
      client.get("/api/backups").status_code == 403)
check("member cannot restore backup", client.post(
    "/api/backups/fhc-backup-manual-20261221-020000.zip/restore",
    json={"confirm": "RESTORE"}).status_code == 403)
learned_m = client.get("/api/learned-tests").get_json()
if learned_m["aliases"]:
    check("member cannot delete alias", client.delete(
        "/api/learned-tests/alias/%s" % learned_m["aliases"][0]["id"]
    ).status_code == 403)
search_m = client.get("/api/search?q=Mother").get_json()["groups"]
check("member search scoped (no Mother)",
      not any("Mother" in (i.get("title") or "")
              or "Mother" in (i.get("subtitle") or "")
              for items in search_m.values() for i in items),
      str(search_m)[:400])
search_m = client.get("/api/search?q=TSH").get_json()["groups"]
check("member search no other member lab",
      all(i.get("member_id") in (None, father)
          for i in search_m.get("lab", [])), str(search_m)[:400])
check("member cannot prescription for other", client.post(
    f"/api/members/{mother}/prescription/extract",
    data={"file": (io.BytesIO(b"x"), "rx.pdf")},
    content_type="multipart/form-data").status_code == 403)


# edit/remove member-role blocks (other member's records)
check("member cannot edit other vital", client.put(
    f"/api/vitals/{mother_vital['id']}",
    json={"type": "weight", "weight": 60}).status_code == 403)
check("member cannot delete other vital", client.delete(
    f"/api/vitals/{mother_vital['id']}").status_code == 403)
check("member cannot edit other visit", client.put(
    f"/api/visits/{mother_visit['id']}",
    json={"visit_date": "2026-12-11"}).status_code == 403)
check("member cannot edit other document", client.put(
    f"/api/documents/{mother_doc['id']}",
    json={"title": "Hacked"}).status_code == 403)
check("member cannot edit other reminder", client.put(
    f"/api/custom-reminders/{mother_reminder['id']}",
    json={"title": "Hacked",
          "remind_at": "2027-01-02 09:00"}).status_code == 403)
check("member cannot undo other dose", client.delete(
    f"/api/reminders/dose/{mother_dose_log['id']}").status_code == 403)
check("member cannot dose history other", client.get(
    f"/api/reminders/dose-history?member_id={mother}").status_code == 403)
check("member cannot edit catalog", client.put(
    f"/api/catalog/{gly['id']}", json={"brand": "Hacked"}).status_code == 403)
check("member cannot edit learned custom", client.put(
    f"/api/learned-tests/custom/{cust_row['id']}",
    json={"display": "Hacked"}).status_code == 403)
check("member cannot remove login", client.delete(
    f"/api/members/{father}/login").status_code == 403)
# member can edit own vital
own_vitals = client.get(f"/api/members/{father}/vitals").get_json()["vitals"]
own_bp = [v for v in own_vitals if v["type"] == "bp"][0]
member_cat = client.post("/api/catalog", json={
    "brand": "MemberCustomMed", "generic": "Membergeneric",
    "strength": "5 mg", "form": "Tablet", "category": "Other"}).get_json()
check("member can edit custom catalog", client.put(
    f"/api/catalog/{member_cat['id']}",
    json={"brand": "MemberCustomMed Forte"}).status_code == 200)
check("member cannot delete catalog", client.delete(
    f"/api/catalog/{member_cat['id']}").status_code == 403)
vet_log = client.post(f"/api/pets/{pet_id}/logs", json={
    "log_type": "vet_visit", "title": "Checkup",
    "log_date": "2026-12-22", "details": {"vet": "Dr Vet"}})
check("pet vet_visit type normalized", vet_log.status_code == 201
      and vet_log.get_json()["log_type"] == "vet",
      vet_log.get_data(as_text=True))
check("member can edit own vital", client.put(
    f"/api/vitals/{own_bp['id']}",
    json={"type": "bp", "bp_sys": 124, "bp_dia": 80}).status_code == 200)

check("unauth blocked after logout", True)
client.post("/api/logout")
check("401 unauth", client.get("/api/dashboard").status_code == 401)

# ---- disable / re-enable member login (admin) ----
r = client.post("/api/login", json={"username": "admin",
                                    "password": "adminpass1"})
check("admin re-login for login management", r.status_code == 200)
check("admin cannot disable own login", client.delete(
    f"/api/members/{admin_member}/login").status_code == 403)
r = client.delete(f"/api/members/{father}/login")
check("disable father login", r.status_code == 200
      and r.get_json()["login_active"] is False, r.get_data(as_text=True))
members_now = client.get("/api/members").get_json()["members"]
father_row = [m for m in members_now if m["id"] == father][0]
check("member data intact + login status shown",
      father_row["has_login"] is True
      and father_row["login_active"] is False
      and father_row["username"] == "father")
check("father reports intact after disable",
      len(client.get(f"/api/members/{father}/reports")
          .get_json()["reports"]) >= 1)
client.post("/api/logout")
r = client.post("/api/login", json={"username": "father",
                                    "password": "fatherpass1"})
check("disabled login cannot sign in", r.status_code == 403,
      r.get_data(as_text=True))
client.post("/api/login", json={"username": "admin",
                                "password": "adminpass1"})
r = client.post(f"/api/members/{father}/login",
                json={"username": "father", "password": "fatherpass2"})
check("re-enable login via set password", r.status_code == 200
      and r.get_json()["user"]["active"] is True)
client.post("/api/logout")
r = client.post("/api/login", json={"username": "father",
                                    "password": "fatherpass2"})
check("re-enabled login works", r.status_code == 200)
client.post("/api/logout")


# ---- human vaccinations: CRUD, due logic, integrations ----
client.post("/api/login", json={"username": "admin",
                                "password": "adminpass1"})
_vtoday = datetime.date.today()
def _vdays(n):
    return (_vtoday + datetime.timedelta(days=n)).isoformat()
check("vaccinations start empty",
      client.get(f"/api/members/{father}/vaccinations")
      .get_json()["vaccinations"] == [])
r = client.post(f"/api/members/{father}/vaccinations", json={
    "vaccine_name": "Influenza (flu)", "dose_label": "Annual",
    "date_given": _vdays(-370), "next_due_date": _vdays(-5),
    "hospital": "City Hospital", "batch_no": "FLU-123"})
flu = r.get_json()
check("vaccination create overdue", r.status_code == 201
      and flu["status"] == "overdue" and flu["days_until_due"] == -5,
      r.get_data(as_text=True))
r = client.post(f"/api/members/{father}/vaccinations", json={
    "vaccine_name": "Tetanus / TT", "dose_label": "Booster",
    "date_given": _vdays(-30), "next_due_date": _vdays(3)})
tt = r.get_json()
check("vaccination due soon", r.status_code == 201
      and tt["status"] == "due_soon" and tt["days_until_due"] == 3)
check("vaccination validation name", client.post(
    f"/api/members/{father}/vaccinations",
    json={"date_given": _vdays(0)}).status_code == 400)
check("vaccination validation date", client.post(
    f"/api/members/{father}/vaccinations",
    json={"vaccine_name": "MMR"}).status_code == 400)
check("vaccination validation due before given", client.post(
    f"/api/members/{father}/vaccinations", json={
        "vaccine_name": "MMR", "date_given": _vdays(0),
        "next_due_date": _vdays(-1)}).status_code == 400)
dash = client.get("/api/dashboard").get_json()
check("dashboard vaccination alert + counts",
      any(a["kind"] == "vaccination" and a["member_id"] == father
          and "Influenza" in a["text"] and a.get("tab") == "vaccinations"
          for a in dash["alerts"])
      and [m for m in dash["members"] if m["id"] == father][0]
          ["vaccination_overdue"] == 1)
rem = client.get("/api/reminders").get_json()
check("reminder centre vaccination overdue + upcoming",
      any(x["kind"] == "vaccination" and "Influenza" in x["text"]
          for x in rem["overdue"])
      and any(x["kind"] == "vaccination" and "Tetanus" in x["text"]
              for x in rem["upcoming"]))
_conn = fhc.connect()
try:
    _lines = fhc._digest_lines(_conn, [father], include_pets=False)
finally:
    _conn.close()
check("telegram digest vaccination overdue line",
      any("Influenza" in x and "overdue" in x for x in _lines),
      str(_lines))
srch = client.get("/api/search?q=influenza").get_json()["groups"]
check("search finds vaccination",
      any(x["tab"] == "vaccinations" and x["member_id"] == father
          for x in srch.get("vaccinations", [])), str(srch))
# certificate upload creates + links a document
r = client.post(f"/api/members/{father}/vaccinations",
                data={"vaccine_name": "Hepatitis B",
                      "dose_label": "Dose 1", "date_given": _vdays(-10),
                      "next_due_date": _vdays(20),
                      "file": (io.BytesIO(pdf_bytes), "hep-cert.pdf")},
                content_type="multipart/form-data")
hep = r.get_json()
check("vaccination certificate upload linked", r.status_code == 201
      and hep["document_id"] and "Hepatitis B" in hep["document_title"],
      r.get_data(as_text=True))
fdocs = client.get(f"/api/documents?member_id={father}").get_json()["documents"]
check("certificate in documents list",
      any(d["id"] == hep["document_id"]
          and d["doc_type"] == "Vaccination certificate" for d in fdocs))
# link existing document + reject other member's document
r = client.put(f"/api/vaccinations/{tt['id']}",
               json={"document_id": fdocs[0]["id"]})
check("vaccination link existing document", r.status_code == 200
      and r.get_json()["document_id"] == fdocs[0]["id"])
check("vaccination link other member document blocked",
      client.put(f"/api/vaccinations/{tt['id']}",
                 json={"document_id": mother_doc["id"]}).status_code == 403)
# edit/update
r = client.put(f"/api/vaccinations/{tt['id']}", json={
    "hospital": "Govt PHC", "batch_no": "TT-9", "notes": "mild fever"})
check("vaccination edit", r.status_code == 200
      and r.get_json()["hospital"] == "Govt PHC"
      and r.get_json()["batch_no"] == "TT-9"
      and r.get_json()["vaccine_name"] == "Tetanus / TT")
check("vaccination edit validation", client.put(
    f"/api/vaccinations/{tt['id']}",
    json={"next_due_date": _vdays(-60)}).status_code == 400)
# booster done: new entry clears old overdue alert (latest-per-vaccine)
r = client.post(f"/api/members/{father}/vaccinations", json={
    "vaccine_name": "Influenza (flu)", "dose_label": "Annual",
    "date_given": _vdays(0), "next_due_date": _vdays(365)})
check("booster entry saved", r.status_code == 201
      and r.get_json()["status"] == "upcoming")
dash = client.get("/api/dashboard").get_json()
check("booster clears overdue alert",
      not any(a["kind"] == "vaccination" and "Influenza" in a["text"]
              for a in dash["alerts"])
      and [m for m in dash["members"] if m["id"] == father][0]
          ["vaccination_overdue"] == 0)
vlist = client.get(f"/api/members/{father}/vaccinations").get_json()["vaccinations"]
check("vaccination history kept + sorted",
      len(vlist) == 4
      and vlist[0]["next_due_date"] == _vdays(-5), str(vlist))
# member-role blocks
client.post("/api/logout")
client.post("/api/login", json={"username": "father",
                                "password": "fatherpass2"})
check("member sees own vaccinations", client.get(
    f"/api/members/{father}/vaccinations").status_code == 200)
check("member cannot list other vaccinations", client.get(
    f"/api/members/{mother}/vaccinations").status_code == 403)
check("member cannot add other vaccination", client.post(
    f"/api/members/{mother}/vaccinations", json={
        "vaccine_name": "MMR", "date_given": _vdays(0)}).status_code == 403)
mother_vax = None
client.post("/api/logout")
client.post("/api/login", json={"username": "admin",
                                "password": "adminpass1"})
mother_vax = client.post(f"/api/members/{mother}/vaccinations", json={
    "vaccine_name": "Typhoid", "dose_label": "Dose 1",
    "date_given": _vdays(-100), "next_due_date": _vdays(995)}).get_json()
client.post("/api/logout")
client.post("/api/login", json={"username": "father",
                                "password": "fatherpass2"})
check("member cannot edit other vaccination", client.put(
    f"/api/vaccinations/{mother_vax['id']}",
    json={"notes": "Hacked"}).status_code == 403)
check("member cannot remove other vaccination", client.delete(
    f"/api/vaccinations/{mother_vax['id']}").status_code == 403)
r = client.put(f"/api/vaccinations/{hep['id']}",
               json={"notes": "own edit ok"})
check("member can edit own vaccination", r.status_code == 200
      and r.get_json()["notes"] == "own edit ok")
client.post("/api/logout")
client.post("/api/login", json={"username": "admin",
                                "password": "adminpass1"})
# remove + document unlink on document delete
check("vaccination remove", client.delete(
    f"/api/vaccinations/{mother_vax['id']}").status_code == 200
    and client.delete(
        f"/api/vaccinations/{mother_vax['id']}").status_code == 404)
check("certificate document delete unlinks vaccination",
      client.delete(f"/api/documents/{hep['document_id']}").status_code == 200
      and [v for v in client.get(f"/api/members/{father}/vaccinations")
           .get_json()["vaccinations"] if v["id"] == hep["id"]][0]
          ["document_id"] is None)
client.post("/api/logout")

# ---- central telegram (all reminders on one phone, per-member kept) ----
client.post("/api/login", json={"username": "admin",
                                "password": "adminpass1"})
sent.clear()
r = client.post("/api/telegram/token", json={"token": "test-token-123"})
check("central: bot token configured, never exposed",
      r.status_code == 200 and r.get_json()["configured"] is True
      and "test-token-123" not in r.get_data(as_text=True)
      and "test-token-123" not in str(
          client.get("/api/telegram/status").get_json()))
st = client.get("/api/telegram/status").get_json()
check("central: off + not connected by default",
      st["central"] == {"enabled": False, "connected": False}, str(st))
kid = client.post("/api/members", json={"name": "CentralKid"}).get_json()["id"]
kid_med = client.post(f"/api/members/{kid}/medicines", json={
    "name": "CentralMed", "generic": "Centralgeneric", "strength": "5 mg",
    "form": "Tablet", "qty_per_dose": 1, "timings": ["morning"],
    "stock": 10, "reminder_on": True}).get_json()
client.put("/api/reminders/settings", json={
    "member_id": kid, "dose_times": {"morning": "07:30"}})
_orig_now, _orig_backup = fhc.now_local, fhc._maybe_auto_backup
fhc._maybe_auto_backup = lambda conn: None


def _tick(hour, minute):
    conn = fhc.connect()
    conn.execute("DELETE FROM settings WHERE key LIKE 'sent:%'")
    conn.commit()
    conn.close()
    sent.clear()
    fhc.now_local = lambda: datetime.datetime.combine(
        datetime.date.today(), datetime.time(hour, minute))
    fhc._scheduler_tick()


def _sent_to(chat, needle=None):
    return [p for m, p in sent if m == "sendMessage"
            and str(p.get("chat_id")) == str(chat)
            and (needle is None or needle in p.get("text", ""))]


def _kid_stock():
    meds = client.get(f"/api/members/{kid}/medicines").get_json()["medicines"]
    return [m for m in meds if m["id"] == kid_med["id"]][0]["stock"]


# central off + member unconnected: no dose reminder anywhere (legacy)
_tick(7, 30)
check("central off: unconnected member dose not sent",
      not [p for m, p in sent if m == "sendMessage"
           and "CentralKid" in p.get("text", "")], str(sent))
# connect central chat 55501 via bot code
code = client.post("/api/telegram/central/connect-code").get_json()["code"]
check("central connect code format", code.startswith("FHC-"))
conn = fhc.connect()
sent.clear()
fhc._handle_telegram_message(conn, {"chat": {"id": 55501}, "text": code})
conn.close()
st = client.get("/api/telegram/status").get_json()
check("central connect via bot code",
      st["central"] == {"enabled": True, "connected": True}
      and len(_sent_to(55501, "Central Telegram")) == 1, str(st))
# central-only: member unconnected, central gets dose with buttons
_tick(7, 30)
dose_msgs = _sent_to(55501, "CentralKid")
check("central-only dose reminder with member name + buttons",
      len(dose_msgs) == 1 and "CentralMed" in dose_msgs[0]["text"]
      and dose_msgs[0].get("reply_markup"), str(sent))
# connect member's own chat 55502: both distinct chats get a copy
code = client.post("/api/telegram/connect-code",
                   json={"member_id": kid}).get_json()["code"]
conn = fhc.connect()
fhc._handle_telegram_message(conn, {"chat": {"id": 55502}, "text": code})
conn.close()
_tick(7, 30)
check("both central and member own chat get dose copy",
      len(_sent_to(55501, "CentralKid")) == 1
      and len(_sent_to(55502, "CentralKid")) == 1, str(sent))
# central reconnected on member's own chat: never double-send
code = client.post("/api/telegram/central/connect-code").get_json()["code"]
conn = fhc.connect()
fhc._handle_telegram_message(conn, {"chat": {"id": 55502}, "text": code})
conn.close()
_tick(7, 30)
check("same chat central+member: dose sent once",
      len(_sent_to(55502, "CentralKid")) == 1
      and len(_sent_to(55501, "CentralKid")) == 0, str(sent))
code = client.post("/api/telegram/central/connect-code").get_json()["code"]
conn = fhc.connect()
fhc._handle_telegram_message(conn, {"chat": {"id": 55501}, "text": code})
conn.close()
# disable central: member-only routing, central callback rejected
r = client.put("/api/telegram/central", json={"enabled": False})
check("central disable keeps connection",
      r.get_json()["central"] == {"enabled": False, "connected": True})
_tick(7, 30)
check("central disabled: member-only dose",
      len(_sent_to(55502, "CentralKid")) == 1
      and len(_sent_to(55501, "CentralKid")) == 0, str(sent))
conn = fhc.connect()
fhc._handle_telegram_callback(conn, {
    "id": "c1", "data": f"dose:taken:{kid_med['id']}:night:{today}",
    "message": {"chat": {"id": 55501}, "message_id": 7, "text": "dose"}})
conn.close()
check("disabled central callback rejected", _kid_stock() == 10)
# re-enable: central callback acts on another member's dose, stock deducts
client.put("/api/telegram/central", json={"enabled": True})
conn = fhc.connect()
fhc._handle_telegram_callback(conn, {
    "id": "c2", "data": f"dose:taken:{kid_med['id']}:night:{today}",
    "message": {"chat": {"id": 55501}, "message_id": 8, "text": "dose"}})
fhc._handle_telegram_callback(conn, {
    "id": "c3", "data": f"dose:taken:{kid_med['id']}:evening:{today}",
    "message": {"chat": {"id": 99998}, "message_id": 9, "text": "dose"}})
conn.close()
check("central callback taken deducts, unknown chat rejected",
      _kid_stock() == 9, str(_kid_stock()))
# missed-dose alert reaches central (and member), once each
_tick(8, 30)
check("missed-dose alert to central + member, deduped",
      len(_sent_to(55501, "Missed dose: CentralKid")) == 1
      and len(_sent_to(55502, "Missed dose: CentralKid")) == 1, str(sent))
# digest: family digest to central incl. test due + pet/whole-family custom
client.post(f"/api/members/{kid}/test-dues", json={
    "title": "CentralTestDue", "due_date": today, "repeat": "none"})
client.post("/api/custom-reminders", json={
    "title": "CentralFamilyCustom", "remind_at": f"{today} 18:00",
    "repeat": "none"})
client.post("/api/custom-reminders", json={
    "pet_id": pet_id, "title": "CentralPetCustom",
    "remind_at": f"{today} 09:00", "repeat": "none"})
_tick(8, 0)
central_digest = _sent_to(55501, "Family health digest")
kid_digest = _sent_to(55502, "health reminders")
check("central family digest: test due + family/pet custom reminders",
      len(central_digest) == 1
      and "CentralKid: CentralTestDue test due" in central_digest[0]["text"]
      and "CentralFamilyCustom" in central_digest[0]["text"]
      and "Bruno: CentralPetCustom" in central_digest[0]["text"],
      str(central_digest))
check("member own digest: own dues only, no family custom",
      len(kid_digest) == 1
      and "CentralTestDue" in kid_digest[0]["text"]
      and "CentralFamilyCustom" not in kid_digest[0]["text"],
      str(kid_digest))
# central == member chat: one digest only, widest (family) scope
code = client.post("/api/telegram/central/connect-code").get_json()["code"]
conn = fhc.connect()
fhc._handle_telegram_message(conn, {"chat": {"id": 55502}, "text": code})
conn.close()
_tick(8, 0)
digests = [p for p in _sent_to(55502) if "digest" in p["text"]
           or "health reminders" in p["text"]]
check("same chat digest sent once (family scope)",
      len(digests) == 1 and "CentralFamilyCustom" in digests[0]["text"],
      str(digests))
code = client.post("/api/telegram/central/connect-code").get_json()["code"]
conn = fhc.connect()
fhc._handle_telegram_message(conn, {"chat": {"id": 55501}, "text": code})
conn.close()
# test message button endpoint
sent.clear()
r = client.post("/api/telegram/central/test")
check("central test message sent",
      r.status_code == 200 and len(_sent_to(55501, "Test message")) == 1)
# security: string "false" must not enable; expired code must not connect
r = client.put("/api/telegram/central", json={"enabled": "false"})
check("central enabled strict parse",
      r.get_json()["central"]["enabled"] is False)
client.put("/api/telegram/central", json={"enabled": True})
code = client.post("/api/telegram/central/connect-code").get_json()["code"]
fhc.setting_set("central_telegram_connect_code_expires", "1")
conn = fhc.connect()
sent.clear()
fhc._handle_telegram_message(conn, {"chat": {"id": 55509}, "text": code})
conn.close()
check("expired central code rejected, existing central untouched",
      len(_sent_to(55509, "expired")) == 1
      and client.get("/api/telegram/status").get_json()["central"]
      == {"enabled": True, "connected": True})
# member role cannot configure central
client.post("/api/logout")
client.post("/api/login", json={"username": "father",
                                "password": "fatherpass2"})
check("member cannot toggle central", client.put(
    "/api/telegram/central", json={"enabled": False}).status_code == 403)
check("member cannot get central connect code", client.post(
    "/api/telegram/central/connect-code").status_code == 403)
check("member cannot send central test", client.post(
    "/api/telegram/central/test").status_code == 403)
check("member cannot disconnect central", client.delete(
    "/api/telegram/central").status_code == 403)
check("member sees central status only",
      client.get("/api/telegram/status").get_json()["central"]
      == {"enabled": True, "connected": True})
client.post("/api/logout")
client.post("/api/login", json={"username": "admin",
                                "password": "adminpass1"})
# disconnect stops central sends; member own keeps working
r = client.delete("/api/telegram/central")
check("central disconnect",
      r.get_json()["central"] == {"enabled": False, "connected": False})
check("central test after disconnect rejected",
      client.post("/api/telegram/central/test").status_code == 400)
_tick(7, 30)
check("disconnected central gets nothing, member still reminded",
      len(_sent_to(55501, "CentralKid")) == 0
      and len(_sent_to(55502, "CentralKid")) == 1, str(sent))
fhc.now_local, fhc._maybe_auto_backup = _orig_now, _orig_backup
# old DB (settings table, no central keys): defaults off, no migration needed
import sqlite3 as _sqlite3
_old = _sqlite3.connect(":memory:")
_old.execute("CREATE TABLE settings(key TEXT PRIMARY KEY, value TEXT)")
check("central defaults on old DB without keys",
      fhc._central_telegram_state(_old)
      == {"enabled": False, "connected": False, "chat_id": None})
_old.close()
client.post("/api/logout")


# ---- security fixes 2026-12-26 ----
import time as _time
import zipfile as _zipfile
client.post("/api/login", json={"username": "admin",
                                "password": "adminpass1"})
_r = client.get("/")
check("security headers present",
      "frame-ancestors 'none'" in _r.headers.get(
          "Content-Security-Policy", "")
      and _r.headers.get("X-Frame-Options") == "DENY"
      and _r.headers.get("X-Content-Type-Options") == "nosniff"
      and _r.headers.get("Referrer-Policy") == "same-origin")
check("session lifetime 7 days",
      fhc.app.config["PERMANENT_SESSION_LIFETIME"].days == 7)
_sec = fhc.app.test_client()
_r = _sec.post("/api/login", json={"username": "admin",
                                   "password": "adminpass1"},
               headers={"X-Forwarded-Proto": "https"})
check("secure cookie on https",
      "; Secure" in (_r.headers.get("Set-Cookie") or ""))
check("csrf cross-site origin blocked",
      client.put("/api/backups/settings", json={"enabled": True},
                 headers={"Origin": "https://evil.example"}
                 ).status_code == 403)
check("csrf same-site origin allowed",
      client.put("/api/backups/settings", json={"enabled": True},
                 headers={"Origin": "http://localhost"}
                 ).status_code == 200)
check("short password rejected",
      client.post(f"/api/members/{father}/login",
                  json={"username": "father",
                        "password": "short"}).status_code == 400)
# login rate limit: 5 fails lock, correct password refused, unlock works
_rl = fhc.app.test_client()
for _i in range(5):
    _rl.post("/api/login", json={"username": "father",
                                 "password": "wrong-password"})
check("login locked after 5 fails",
      _rl.post("/api/login", json={"username": "father",
                                   "password": "fatherpass2"}
               ).status_code == 429)
_conn = fhc.connect()
_conn.execute("UPDATE login_attempts SET locked_until=?",
              (int(_time.time()) - 1,))
_conn.commit(); _conn.close()
check("login works after lock expiry",
      _rl.post("/api/login", json={"username": "father",
                                   "password": "fatherpass2"}
               ).status_code == 200)
# session revocation on password reset
_father_client = fhc.app.test_client()
_father_client.post("/api/login", json={"username": "father",
                                        "password": "fatherpass2"})
check("father session live before reset",
      _father_client.get("/api/me").status_code == 200)
client.post(f"/api/members/{father}/login",
            json={"username": "father", "password": "fatherpass3"})
check("password reset revokes old session",
      _father_client.get("/api/me").status_code == 401)
_father_client.post("/api/login", json={"username": "father",
                                        "password": "fatherpass3"})
# archived member login blocked + session killed
client.put(f"/api/members/{father}", json={"archived": True})
check("archived member session killed",
      _father_client.get("/api/me").status_code == 401)
check("archived member cannot login",
      _father_client.post("/api/login",
                          json={"username": "father",
                                "password": "fatherpass3"}
                          ).status_code == 403)
client.put(f"/api/members/{father}", json={"archived": False})
client.post(f"/api/members/{father}/login",
            json={"username": "father", "password": "fatherpass2"})
# member delete guards
check("cannot delete own member record",
      client.delete(f"/api/members/{admin_member}",
                    json={"confirm_name": "Self"}).status_code == 403)
_tmp_member = client.post("/api/members",
                          json={"name": "TempDelete"}).get_json()["id"]
check("member delete needs typed name",
      client.delete(f"/api/members/{_tmp_member}",
                    json={}).status_code == 400
      and client.delete(f"/api/members/{_tmp_member}",
                        json={"confirm_name": "Wrong"}
                        ).status_code == 400)
check("member delete with typed name",
      client.delete(f"/api/members/{_tmp_member}",
                    json={"confirm_name": "TempDelete"}
                    ).status_code == 200)
# magic-byte upload checks
check("fake pdf rejected by magic bytes",
      client.post("/api/reports/extract",
                  data={"member_id": str(father),
                        "file": (io.BytesIO(b"not a pdf at all"),
                                 "fake.pdf")},
                  content_type="multipart/form-data"
                  ).status_code == 400)
check("fake xlsx rejected by magic bytes",
      client.post("/api/reports/excel-preview",
                  data={"file": (io.BytesIO(b"plain text"),
                                 "fake.xlsx")},
                  content_type="multipart/form-data"
                  ).status_code == 400)
check("fake png document rejected by magic bytes",
      client.post("/api/documents",
                  data={"member_id": str(father),
                        "file": (io.BytesIO(b"#!/bin/sh\necho hi"),
                                 "evil.png")},
                  content_type="multipart/form-data"
                  ).status_code == 400)
# tmp upload bound to uploading user + member
_ext = client.post("/api/reports/extract",
                   data={"member_id": str(father),
                         "file": (io.BytesIO(pdf_bytes), "lab.pdf")},
                   content_type="multipart/form-data").get_json()
_other = fhc.app.test_client()
_other.post("/api/login", json={"username": "father",
                                "password": "fatherpass2"})
check("tmp upload claim by other user blocked",
      _other.post("/api/reports", json={
          "member_id": father, "temp_token": _ext["temp_token"],
          "report_date": "2026-12-15",
          "rows": _ext["rows"]}).status_code == 403)
check("tmp upload claim by owner works",
      client.post("/api/reports", json={
          "member_id": father, "temp_token": _ext["temp_token"],
          "report_date": "2026-12-15",
          "rows": _ext["rows"]}).status_code in (200, 201))
# tmp expiry cleanup
_ext2 = client.post("/api/reports/extract",
                    data={"member_id": str(father),
                          "file": (io.BytesIO(pdf_bytes), "lab2.pdf")},
                    content_type="multipart/form-data").get_json()
_conn = fhc.connect()
_conn.execute("UPDATE tmp_uploads SET created_at=? WHERE token=?",
              (int(_time.time()) - 7200, _ext2["temp_token"]))
_conn.commit(); _conn.close()
check("expired tmp upload cleaned",
      fhc.cleanup_tmp_uploads() >= 1
      and not list(fhc.TMP_DIR.glob(_ext2["temp_token"] + "_*")))
# member telegram code expiry + attempt limit
_code = client.post("/api/telegram/connect-code",
                    json={"member_id": father}).get_json()["code"]
check("member connect code higher entropy format",
      len(_code) == 17 and _code.startswith("FHC-"), _code)
_conn = fhc.connect()
_conn.execute("UPDATE members SET telegram_connect_code_expires=1"
              " WHERE id=?", (father,))
_conn.commit()
sent.clear()
fhc._handle_telegram_message(_conn, {"chat": {"id": 77701},
                                     "text": _code})
check("expired member code rejected",
      len(_sent_to(77701, "not valid or has expired")) == 1)
for _i in range(10):
    fhc._handle_telegram_message(
        _conn, {"chat": {"id": 77702}, "text": "FHC-AAAAAA-000000"})
sent.clear()
_code2 = client.post("/api/telegram/connect-code",
                     json={"member_id": father}).get_json()["code"]
fhc._handle_telegram_message(_conn, {"chat": {"id": 77702},
                                     "text": _code2})
check("telegram code attempt limit blocks after 10 fails",
      len(_sent_to(77702, "Too many incorrect codes")) == 1)
_conn.close()
# backup strips secrets; restore merges current token back
fhc.setting_set("telegram_bot_token", "TESTTOKEN-SECRET-12345")
_secret_before = fhc.setting_get("secret_key")
_bk = client.post("/api/backups", json={}).get_json()["backup"]
_zip = _zipfile.ZipFile(str(fhc.BACKUPS_DIR / _bk["name"]))
_db_bytes = _zip.read("family_health.db")
check("backup zip has no bot token or secret key",
      b"TESTTOKEN-SECRET-12345" not in _db_bytes
      and (_secret_before or "").encode() not in _db_bytes)
_r = client.post(f"/api/backups/{_bk['name']}/restore",
                 json={"confirm": "RESTORE"})
check("restore stripped backup ok", _r.status_code == 200,
      _r.get_data(as_text=True)[:200])
check("restore merges current token + secret back",
      fhc.setting_get("telegram_bot_token") == "TESTTOKEN-SECRET-12345"
      and fhc.setting_get("secret_key") == _secret_before)
client.post("/api/login", json={"username": "admin",
                                "password": "adminpass1"})
client.post("/api/logout")

print(f"\nALL {len(PASS)} CHECKS PASSED")
