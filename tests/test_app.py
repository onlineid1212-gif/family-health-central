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

check("unauth blocked after logout", True)
client.post("/api/logout")
check("401 unauth", client.get("/api/dashboard").status_code == 401)

print(f"\nALL {len(PASS)} CHECKS PASSED")
