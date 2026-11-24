# Multi-station design (several scan PCs, one archive)

Status: **phases 0 and 4 built in v1.9, phase 1 in v1.10, phase 1b in v1.11, phase 2 in v1.12, phase 3 in v1.11 (phone + tether spool) and v1.19 (USB frames, capture-only mode, provisional items, duplicate check); station image cache in v1.20.** v1.7–v1.9 enforce one station per archive (`archive.lock`). This document chooses how to lift that limit for the Ministry of Transport (MoT) and orders the work.

**v1.13 (licence):** a Lexi Hub needs a Pro licence with the `hub` feature, installed on the hub (Settings → Licence from an admin station, or `licence.lexilic` in the hub's config folder). The licence's PC count limits how many stations can be paired. Without a valid licence (never installed, or more than 30 days past expiry) the hub keeps serving the archive **read-only**: stations can log in, look, export and recover, but changes wait until the licence is renewed. AI on a hub station runs on the hub, so the hub needs internet access to `ai.lexicoretech.com`.

**v1.20 (image cache on stations):**
- The hub makes small JPEG previews when a station asks (`GET /file?path=…&w=360`; sizes 160, 360, 720, 1200), once per image, and keeps them outside the archive (`<hub secrets dir>/hub-thumbs`, or `LEXI_HUB_THUMBS_DIR`), under 2 GB (`LEXI_HUB_THUMBS_MB`; the least recently served go first, and are simply made again).
- Every file from the hub now has an ETag; a station that already has the image asks "still this one?" and gets a 304 without the bytes.
- The station keeps each image it shows (`app/src-tauri/src/imgcache.rs`): previews and full pages, re-checked after 10 minutes, shown from disk while the hub can't be reached, at most 1 GB (least recently shown removed first), deleted when the station is unpaired. Settings → Lexi Hub shows the size and has **Clear**.
- Library covers and page strips use 360 px previews, the page view 1200 px. A 1.6 MB phone page is a 7 KB list preview, so a library of 200 items opens with about 1–5 MB instead of 100–300 MB over the network.

**v1.12 progress (phase 2, item leases):**
- **Two PCs can no longer overwrite each other on the same item.** The station that has an item open (Item or Scan screen) holds its **lease**: the hub keeps it in memory with station, operator and last heartbeat. The app renews it every 30 s and releases it when the screen closes.
- **Every change from another station is refused by the hub** with who has it: "this item is being edited at Scan PC 2 by Dara Sok — you can look at it, but changes wait until they close it (or take it over)". Reads are never blocked. The check covers every item-changing method (metadata, pages, enhancement, OCR, PDF, QC, redaction, 3D, storage repair, plus batch `jobs.enqueue` and `unit.assign`).
- The same PC keeps its lease across an app restart. A lease with no heartbeat for **5 minutes** lapses (`LEXI_LEASE_TTL`). A live lease is taken over only with a two-step **Take over** button, logged on the hub console. Revoking a station drops its leases at once.
- **Screens:** a yellow banner on the Item and Scan screens ("Being edited at … since …"), and a "✎ Scan PC 2 by Dara Sok" badge on Library cards (the "who is working on what" view), updated live. On a desktop the same methods exist and always succeed, so nothing changes there.
- **Also fixed:** phone/tether shots waiting in the spool are now resent in the order they were taken (time-ordered ids; before, the order could come out random).
- **Tests:** two stations against a real hub on SQLite and PostgreSQL and both frozen editions (blocked writes with the message, free items, restart, release, lapse, take-over, `item.leases`, live `lease.update`, revoke), plus the desktop methods. Screenshots 73–75.

**v1.11 progress (phase 1b, capture on hub stations):**
- **Phone link and tethered camera now work on a hub-connected PC.** The PC's own engine runs as a **capture agent** with no archive. It drives the phone page and gphoto2, and keeps every shot in a local **spool** (`<app data>/capture-spool`: the file plus a `.json` note with item, source and time).
- The desktop app sends each shot to the hub (upload + `scan.capture source=phone|tethered`), so grading is the same as on a desktop: phone = access, tethered RAW = master with a session. The spool copy is deleted only after the hub has it.
- **If the hub can't be reached**, shots stay in the spool and the Scan screen says how many are waiting. They are sent, oldest first, as soon as the hub connection comes back (and after an app restart). Since v1.19 USB-camera frames go through the spool too, and with the hub down the station runs in capture-only mode (§4.3).
- Colour-target shots from the tethered camera go straight to the hub's `session.target`.
- **Tests:** agent mode with a phone upload and a (fake) gphoto2 shot feeding a real hub, the spool surviving a restart, sources and grades on the hub, the RAW kept byte-for-byte; the Rust `resend_spool` against a live hub.

**v1.10 progress (phase 1, Lexi Hub):**
- `lexi-engine hub --root <archive> --name <server IP or *.lan name>` serves one archive over HTTPS, on SQLite or PostgreSQL. `scripts/lexi-hub.service` runs it under systemd.
- **Pairing:** `--pair "Scan PC 1"`, or Settings → Stations on the hub, prints a one-time code: `lexihub:https://…#<token>.<CA fingerprint>`. The station checks the hub's certificate against the code and trusts only that CA from then on (pinning). Nothing is installed in Windows and there is no warning to click through. The admin can revoke a station at once.
- **Sessions:** one per station, so each station has its own logged-in operator. PREMIS records the station (`Lexi Digital Scan 1.10.0 @ Scan PC 2`).
- **Paths:** a station never names a file on the hub's disk. It uploads (SHA-256 checked) and refers to the upload. Outputs always go to the archive's `exports/` and are downloaded to where the user chose.
- **Desktop app:** unchanged screens. The Rust layer (`src-tauri/src/hub.rs`) routes calls, uploads, downloads, images (`lexihub://`) and the event stream (resumes after a drop). Settings → Lexi Hub holds the pairing code.
- ~~Not yet (phase 1b): the phone link and the tethered camera on a hub station.~~ Done in v1.11 (above).
- **Tests:** two stations against a real hub on both databases (pinned TLS, wrong token, per-station roles, upload hash, refused paths, events + resume, export download, revoke), plus the Rust client against a live hub (`cargo test hub`).

**v1.9 progress:**
- **Phase 0 done.** `engine/lexi_engine/db.py` runs the same engine on SQLite or PostgreSQL 16. The whole suite passes on both, and `scripts/test-matrix.sh` plus `.github/workflows/engine.yml` run it on both.
- **Phase 4 done, early.** `lexi-engine migrate-catalog <archive> <postgresql-url>` (or RPC `catalog.migrate`) moves an existing archive's catalogue onto the server and checks every table, row counts and contents, before switching over. catalog.db is kept beside it.

## 1. What has to stay true

- **One archive.** One accession sequence, one PREMIS log, one set of AIPs, and replicas that all stations write into.
- **Capture stays at the station.** USB cameras, the phone link (Wi-Fi to the station), gphoto2 tethering and colour-target QA need the hardware next to the operator.
- **A dropped network must not stop scanning.** The operator keeps capturing. Pages sync when the link comes back, and nothing is lost or numbered twice.
- **Four-eyes QC and roles work across stations.** One operator scans at station A; another approves at station B.
- **Same app, same RPC surface.** The React app and its ~200 RPC methods must not fork into "local" and "networked" versions.

## 2. What the code looks like today (measured, v1.8)

| | |
|---|---|
| Catalogue | SQLite (WAL), schema v7, 13 tables |
| SQL call sites outside `catalog.py` | 58, in 8 modules (`storage`, `arrangement`, `server`, `capture_std`, `qc`, `authority`, `auth`, `premis`) |
| Files written under the archive root | 24 code paths (pages, derivatives, OCR, AIP staging, reports) |
| Item IDs | UUIDs already. Accession numbers come from a per-archive sequence. |

So "swap `Catalog` for a client" means touching every module that runs SQL. The design below keeps the SQL and moves where it runs.

## 3. Options

**A. Shared SQLite on a NAS / SMB share.** Rejected. SQLite's locking is unreliable over network file systems, and WAL mode does not work on them at all. This is how archives get corrupted.

**B. Central PostgreSQL; every station's engine connects to it directly.** Smallest code change: a dialect shim (`?` → `%s`, `INSERT OR IGNORE` → `ON CONFLICT DO NOTHING`, and so on). But:
- every station holds database credentials;
- port 5432 is open across the ministry LAN;
- there is no offline mode, because every click is a database round trip.

**C. Lexi Hub: the engine runs on a server; stations are clients with a local spool.** The current engine runs unchanged as a service on the MoT server, on PostgreSQL, behind HTTPS with per-operator tokens. The station app speaks the same JSON-RPC to it, over HTTPS instead of stdio. Capture-side work runs on the station:
- camera, phone link, tether;
- crop, deskew and enhancement previews.

The station uploads committed pages. A small local spool keeps capture going when the hub is unreachable.

**D. The eLibrary as the catalogue.** Rejected. The eLibrary is the access system. The preservation catalogue (versions, PREMIS, fixity, QC, restricted masters) must not depend on a public-facing web app. It also needs repo access we don't have.

## 4. Recommendation: C (Lexi Hub)

- It keeps one implementation of every rule (QC gate, access control, AIP building, authority matching). The rules run in one place: the hub.
- Credentials and the database stay on the server. Stations hold an operator token only.
- Offline capture is a bounded problem: queue *capture*, not the whole catalogue.
- Heavy work can go where the CPU is. OCR and enhancement can run on the station for its own items (it already does today), or on the hub when the station is a light laptop.

### 4.1 Pieces

```
 Scan station (Tauri app)                         MoT server room
 ┌───────────────────────────┐   HTTPS 443     ┌────────────────────────────────┐
 │ React app (unchanged)     │  JSON-RPC +     │ Lexi Hub                        │
 │ engine (local mode):      │  file upload    │  = lexi_engine (server mode)    │
 │  capture, phone, tether,  │ ──────────────▶ │  PostgreSQL 16 (catalogue)      │
 │  previews, OCR/enhance    │                 │  archive files on NAS / disk    │
 │ spool.sqlite (offline q.) │ ◀────────────── │  replicas: 2nd disk, S3 (Object │
 │ station cert + token      │   events (SSE)  │  Lock) as today                 │
 └───────────────────────────┘                 └────────────────────────────────┘
```

- **Hub service:** `lexi-engine hub` (built in v1.10), a systemd service (`scripts/lexi-hub.service`) or a Windows service. The RPC dispatcher it already has gets an HTTP front, with events over Server-Sent Events instead of stdout.
- **Database:** PostgreSQL 16. Catalogue SQL goes through one `db` adapter, so the same statements run on SQLite (single station) and PostgreSQL (hub). The test suite runs against both.
- **Files:** the hub owns the archive root. Stations never write there directly. They upload a page (bytes + SHA-256), and the hub verifies the hash before registering it.
- **Auth:** the existing operators and roles (`auth.NEEDS`) move to the hub. Each station gets a station token. Each operator signs in, and their PIN becomes a password or an AD login. Every RPC carries the operator, as it does now.

### 4.2 Concurrency: item leases replace the archive lock

- Opening an item for editing takes a **lease**: item, station, operator, heartbeat. Built in v1.12 in hub memory (not a table): a hub restart clears leases, which is safe because the open screens take them again within 30 s.
- Other stations see the item as "being edited at Station 2 by Dara" and open it read-only.
- A stale lease (no heartbeat for 5 minutes) lapses by itself; a live one can be taken over with a two-step confirmation.
- Accession numbers, QC decisions, AIP builds and replication jobs are hub-side. They are serialised by the hub's single job queue, as now, so they can't race.

### 4.3 Offline capture (the spool)

When the hub is unreachable, the station switches to **capture-only mode**. The screen says so clearly. The operator can still:
- create a *provisional* item (UUID, title, type; no accession number yet);
- capture pages, from camera, phone or tether, with colour QA;
- run previews.

Everything else is greyed out: QC, export, storage, and editing items that live on the hub.

Pages wait in `spool.sqlite` plus a spool folder on the station. When the hub is back, the station uploads them oldest first, resuming after interruptions with the same chunk-and-hash logic as the S3 multipart code. The hub:
- assigns the accession number on arrival;
- records PREMIS *capture* events with the original capture time and station.

**Built in v1.19:**
- **Spool:** the station's capture agent keeps every shot (USB frame, phone, tethered) as a file plus a `.json` note in `<app data>/capture-spool`; provisional items are `capture-spool/provisional/prov-<time>-<hex>.json` (type, title, metadata, start time). Not a `spool.sqlite`: plain files written note-last are enough, and a crash never leaves a half-written shot that gets sent.
- **Detecting "offline":** a request that cannot reach the hub (connect error, dropped connection) switches the station to capture-only mode; a hub that *answers* with a refusal (lease, permission) does not. The app comes back by itself when the hub's event stream reconnects.
- **What works offline:** Library shows the items waiting for the hub and "New scan (provisional)"; the Scan screen captures from the USB camera, phone or tethered camera. Everything else in the sidebar is greyed out. Operators sign in on the hub, so capture-only mode runs without a login; nothing reaches the archive until a signed-in session sends it, and the hub records each shot under that session's operator and station with the original time.
- **Back online:** first each provisional item is created on the hub (`item.create` with `provisional: {id, created}`; the hub gives the accession number and answers a repeated request with the same item, so a lost answer never makes two), then the shots go oldest first with `captured_at` (stored on the page and in its PREMIS capture event). Uploads are SHA-256 checked as before; a shot that fails stays in the spool and the rest wait in order.
- **Grading:** a shot that reached the hub late is graded without the hub's current capture session (the hub cannot know what target or light it was taken under), so it is access-grade. Masters need the hub online.
- **Duplicates:** the hub compares the first 3 original pages with other items of the same type (dHash cached per page, Hamming ≤ 24 of 256 bits; re-shot pages measured 11–19, different pages 95+). Matches are reported to the station after the sync ("looks like LDS-…") and as a `duplicate_item` QC warning, for a cataloguer to decide. Nothing is merged. Pages captured before v1.19 get their hash when compared, at most 300 per check.
- Code: `server.py` `agent.keep_frame` / `agent.provisional_*`, `item.duplicates`, `scan.capture captured_at`, `item.create provisional`; `qc.item_duplicates`; Rust `hub.rs` `is_offline`, `sync_provisional`, `resend_spool`, `finish_provisional`; `lib.rs` routing; `HubOffline.tsx`.

**Conflicts.** Provisional items are new by definition, so the only conflict is a duplicate: the same book captured twice. The hub flags it with a perceptual-hash match on the first pages and asks a cataloguer. It never merges on its own.

### 4.4 Sizing for the MoT network (assumptions to confirm)

The numbers below assume 12 MP pages, TIFF masters (~16 MB per page) and 600 pages per station per day.

| Link from scan room to hub | Upload time per station-day (~9.6 GB) | Fits |
|---|---|---|
| 1 Gbit/s wired LAN (same building) | ~2 min | Live, page by page |
| 100 Mbit/s LAN or good Wi-Fi | ~15 min | Live |
| 20 Mbit/s VPN (provincial department) | ~1 h 10 min | Spool all day, sync overnight |
| 4G hotspot | Unpredictable | Capture-only; sync at HQ |

Hub disk:
- ~3.5 TB per station-year of masters, plus derivatives (~+25 %);
- replicas double that, per target;
- PostgreSQL itself stays small: under 5 GB for a million pages.

## 5. Migration path

| Phase | Work | Outcome |
|---|---|---|
| 0. Adapter ✅ v1.9 | All SQL goes through `Catalog.conn()`: SQLite gets the plain connection, PostgreSQL a translating one (`db.translate`). One schema per archive. The suite runs on SQLite and PostgreSQL (CI matrix). | Done. No behaviour change on SQLite (same suite, same results). |
| 1. Hub ✅ v1.10 | HTTPS + SSE front on the dispatcher (`hub.py`), pairing with certificate pinning, per-station sessions, hash-checked uploads, path policy, station "Connect to Lexi Hub" (Settings). | Stations work remotely, several at once for different items. **1b ✅ v1.11:** phone link + tethered camera on a hub station (capture agent + spool). |
| 2. Several stations, safely ✅ v1.12 | Item leases held by the hub: the station with an item open holds it (30 s heartbeat, lapses after 5 min, same PC keeps it across a restart); every change to the item from another station is refused with who has it; a deliberate two-step "Take over"; revoke drops the station's leases. Item/Scan banner and a Library "being edited at X by Y" badge (the "who is working on what" view). The job queue is already hub-side and shared. | 2–5 stations on the MoT LAN without stepping on each other. |
| 3. Offline spool | ✅ Phone + tether shots: v1.11. ✅ USB camera frames, capture-only mode with provisional items (accession given on arrival), original capture time, duplicate check: v1.19. | Provincial or Wi-Fi stations. |
| 4. Move the existing archive ✅ catalogue part, v1.9 | `lexi-engine migrate-catalog <archive> <url>`: copies SQLite → PostgreSQL, checks each table (row count + content fingerprint), switches archive.json, keeps catalog.db renamed. **Still to do with phase 1:** move the files to the hub root and run a full fixity pass. | No lost history: PREMIS events keep their ids and order, and accession and job numbering carry on. |

A single-station archive (SQLite, local folder) remains a supported mode for small libraries. The hub is opt-in.

## 6. Risks

- ~~Phase 0 is the long pole.~~ Done in v1.9 with one adapter instead of 79 rewrites. The translation rules are listed at the top of `db.py`. A new SQL statement must pass on both databases (CI matrix); the usual traps are SQLite-only functions and `GROUP BY` columns that PostgreSQL rejects.
- **Event streaming over HTTP.** Progress events become long-lived SSE connections. MoT proxies or firewalls may cut them, so the client must reconnect and resume from the last event id.
- **Hub as single point of failure.** If the hub is down, stations fall back to capture-only (phase 3, v1.19): scanning goes on, cataloguing, QC and export wait for the hub. Back up PostgreSQL nightly (`pg_dump` → replica targets) alongside the AIPs.
- **Identity.** If the MoT has Active Directory, sign-in should use it (LDAP bind) rather than a second password list. To be confirmed.

## 7. Questions for MoT IT before phase 1

1. Where does the hub run? On the same server as the eLibrary, or a separate VM? OS (Ubuntu or Windows Server)?
2. How do the scan rooms connect to the server room (wired 1 G, 100 M, Wi-Fi)? Will any provincial department scan?
3. Where do archive files live: local disks on the server, a NAS (model, protocol), or both? Which is the off-site or S3 copy?
4. Active Directory / LDAP for sign-in, or local accounts?
5. Can we get a DNS name and an internal TLS certificate for the hub? If not, the hub uses the station-CA approach from the phone link.
6. How many stations, and how many pages a day each, in the first year?

## 8. Estimate

- Phases 0, 1, 1b and 2: done (v1.9–v1.12).
- Phase 3: done in v1.19.
- Phase 4: catalogue move done (v1.9). Moving the files is the time it takes to copy them, plus a fixity pass.
- A pilot on the MoT LAN needs answers 1, 2 and 5. Phase 3 depends on answers 2 and 6.
