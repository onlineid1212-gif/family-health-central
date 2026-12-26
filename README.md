# Family Health Central

Local family health system for ZimaOS / any Docker host. Lab reports with
**local OCR**, medicines, sugar/BP/vitals, Telegram reminders, and dog/pet
health — for the whole family, with per-member logins. **All health data
stays on your own server.** The only outbound traffic is Telegram reminder
messages (medicine name + time) if you enable them.

## Features

- **Members:** 4+ family members, add/archive/remove, profile, allergies,
  conditions, emergency contact, printable emergency card and one-page
  doctor summary.
- **Multi-login:** admin sees everyone; each member login sees only their
  own records (plus pets). Enforced on the server for every request.
- **Lab reports, local OCR:** upload PDF or photo. Text PDFs are read
  directly; photos/scans go through Tesseract OCR inside the container.
  96 lab parameters with aliases are parsed (value, unit, reference range,
  H/L flag). You review and correct extracted values before saving —
  never blind auto-save. Original file is stored. Trend charts per
  parameter and compare-two-reports view included.
- **Vitals:** BP, sugar (fasting/after food/random), weight, SpO2,
  temperature, with 7/30-day averages and charts.
- **Medicines + database:** 362 seeded common Indian medicines
  (brand/generic/strength/form). Search as you type, tap to auto-fill,
  custom medicines save into the database, duplicate-generic and allergy
  warnings, stock counts with low-stock alerts, current/past history.
- **Reminders on Telegram:** dose reminders with Taken/Snooze/Skip buttons
  in Telegram, test-due, doctor visit, refill and pet due reminders,
  adherence tracking, per-member settings and quiet hours. **Central
  Telegram** option: connect one phone to receive ALL family reminders
  (every member's doses with working buttons, missed doses, daily digest
  with test dues, vaccine boosters, pet dues and custom reminders) while
  members can still connect their own Telegram for their own copy — the
  same phone never gets a reminder twice.
- **Human vaccinations:** per-member vaccine log (flu, tetanus/TT,
  hepatitis, typhoid and 16 more quick-picks, custom names allowed) with
  dose, date given, next-due/booster date (auto-suggested intervals,
  editable), hospital, batch, certificate upload/link, edit/remove on
  every entry, one-tap "booster done", dashboard due/overdue alerts and
  Telegram reminders 7 days and 1 day before due.
- **Dog/pets:** vaccinations, deworming and tick/flea, vet visits,
  medicines, weight chart, health notes, documents, timeline, due alerts.
- **Also:** test-due tracker, doctor visit log, documents per member/pet,
  health timeline, elder mode (big buttons), dark mode, admin backup zip.

## Run

See [INSTALL.md](INSTALL.md). Short version:

```bash
docker compose up -d
# open http://<server-ip>:8090 and create the admin account
```

Data (SQLite DB + uploaded reports) lives in `./data` — back that folder
up. Updates never touch it.

## Privacy

- No cloud, no analytics, no external fonts/CDN. Works offline on LAN.
- OCR and parsing run inside the container.
- Telegram token is stored server-side only and never sent to the browser.
- Backups have the Telegram token, session key and connect codes removed
  before zipping (restore merges the current ones back), but a backup
  still contains full family health data — store it safely. Backup zips
  are not passphrase-encrypted.
- **Never port-forward port 8090 to the internet.** Use it on your home
  LAN or through Tailscale (encrypted) only; the app itself serves plain
  HTTP for LAN use. Login is rate-limited, sessions last 7 days, and the
  container app process runs as a non-root user.
- Flags show values outside the lab's own reference range only. This app
  organises records; it does not diagnose or suggest medicine changes.
