# Lexi Digital Scan v1.31

Desktop digitization station by Lexi Core. Scan **photos, books, maps, documents and 3D objects** with a USB camera or a phone over Wi-Fi. The original is always kept locked; enhancement (crop, deskew, page-curl flattening, spread splitting, shadow removal, colour/dust repair, optional AI restoration) creates new versions. Khmer + English OCR produces searchable PDFs (XMP Dublin Core, optional PDF/A). A batch queue handles whole collections. Exports are BagIt packages with Dublin Core, METS, **MARC21** (.mrc + MARCXML) and **BIBFRAME 2.0** (RDF/XML + JSON-LD) for Lexi eLibrary (pushed directly or imported), Koha, Alma, FOLIO and DSpace.

**Archive-grade governance (v1.2):** capture sessions with ColorChecker QA (ΔE2000, FADGI-style star grade) and ruler-measured ppi produce lossless TIFF masters with ICC and MIX technical metadata; phone captures are marked access-grade. Operators log in with roles (operator, cataloguer, approver, admin); every action is a PREMIS 3 event (append-only) shipped as premis.xml. Fixity is re-checked on a schedule with alerts, formats are identified and validated (Siegfried/JHOVE/veraPDF when installed), and items move draft → QC → approved → published with a four-eyes review and automated page-count, duplicate, blank, blur and page-number checks.

**Arrangement and storage (v1.3):** items are arranged in an ISAD(G) hierarchy (fonds → series → file) with reference codes, exported as EAD3 finding aids and MARC 773 links, and labelled with printable Khmer/English QR labels. Every item is preserved as BagIt AIPs on replica targets (NAS, off-site USB…) with a 3-2-1 dashboard, replica verification, repair from a good copy, and a one-click restore drill that rebuilds the whole archive from a single replica.

**Library cataloguing and access (v1.4):** EDTF dates, ALTO OCR and IIIF Presentation 3 manifests in every package, ARK persistent identifiers, rightsstatements.org and LCGFT terms, ALA-LC romanised Khmer titles with the vernacular in linked MARC 880 fields (draft romaniser for cataloguers to correct), and access levels with embargoes: closed items never leave the archive, restricted items are published only from redacted versions.

**Khmer interface (v1.5–v1.6):** every screen switches between English and ខ្មែរ (sidebar, Settings or the login screen), including engine messages such as QC issues and errors; fonts are bundled so offline scan stations render Khmer correctly.

**No GPL code (v1.6):** 3D clean-up runs on permissively licensed libraries (trimesh, fast_simplification, scikit-image), and HEIC photos are read by a decode-only libheif build (v1.6.1), so no GPL code ships in either edition.

- **CLAUDE.md**: architecture, run/build, data rules, RPC, export contract, verified-vs-untested table, roadmap. Start here.
- **THIRD_PARTY_LICENSES.md**: licence audit and the open items to resolve before selling.
- `docs/screenshots/`: the real running app.
- `elibrary-import/`: Laravel package lexicore/scan-import (the eLibrary side).

**New in v1.7:** corrected OCR now also fixes the searchable PDF's hidden text; replicas can be S3 buckets with Object Lock, copies resume and reuse unchanged files, old AIP versions follow a retention policy, a yearly restore-drill reminder, and eLibrary packages can be rebuilt from a replica; an authority file (Library of Congress names/subjects or local, with Khmer forms) links creators and subjects in MARC and BIBFRAME; the phone gets a live camera with page outline and hands-free capture (HTTPS with the station's own certificate); DSLR/mirrorless RAW (DNG, CR2, NEF…) masters with tethered capture and the ColorChecker SG 140; signed automatic updates and opt-in crash reports; and one station per archive is enforced.

**New in v1.8:** very large files go to S3 in resumable parts; maps and large images get deep zoom in the eLibrary viewer (pre-cut IIIF tiles, no image server needed); the authority file can be checked against the Library of Congress for changed or cancelled headings and updated with one click; and a design for several scan stations sharing one archive (`docs/MULTI_STATION.md`).

**New in v1.9:** the catalogue can live on a PostgreSQL server as well as on the scan PC, the first step towards several scan stations sharing one archive. An existing archive moves its catalogue there with every table checked, and the Library of Congress check now runs by itself once a month.

**New in v1.10 — Lexi Hub:** several scan PCs can now work on one archive kept on a server. The hub admin gives each PC a pairing code, and the PC connects securely over the ministry network: the code also checks the server's certificate, so nothing has to be installed. Each PC has its own operator login, files are checked when they arrive, and the audit trail records which PC did what. The phone link and tethered camera on hub-connected PCs come next.

**New in v1.11:** the phone link and tethered DSLR now work on PCs connected to a Lexi Hub. Shots are kept on the PC until the hub has them, so a dropped network loses nothing; they are sent as soon as the connection is back.

**New in v1.31:** the Lexi platform service is now tested in Cloudflare's own runtime too, which caught and fixed a problem that would have stopped it starting on Cloudflare.

**New in v1.30:** crash reports (opt-in, scrubbed) now have somewhere to go: the Lexi platform service stores them grouped, without IP addresses, and Lexi Core admins read them in the portal.

**New in v1.29:** exported finding aids (EAD3) and OCR files (ALTO) are tested against the official schemas.

**New in v1.28:** last month's statistics report is saved by itself on the 1st of each month (English and Khmer, PDF and CSV) in the archive's exports folder; an admin can turn it off. Desktop installers are for Windows and macOS.

**New in v1.27:** the monthly report PDF can be searched, and its figures and Khmer text selected and copied.

**New in v1.26 — monthly report:** Statistics → Monthly report saves one calendar month as a PDF to print or send on (A4: summary, pages per day, by operator, QC problems, and every day of the month) or as a CSV for Excel, in English or Khmer. The numbers are the same as on the screen, counted from the audit trail.

**New in v1.25 — official format IDs built in:** the app now includes Siegfried, the tool archives use to identify file formats against PRONOM (The National Archives' format registry). Checking an item gives every file its PRONOM ID (for example fmt/43 for JPEG), and export packages carry those IDs in their preservation records. Nothing to install; without it the app falls back to its own check.

**New in v1.24 — Statistics:** a new screen for approvers and admins shows how much was scanned each day and by whom, how long items wait for QC, how many pass the first time, the most common QC problems and why items were sent back. It is counted from the audit trail, so nobody can change the numbers. In English and Khmer.

**New in v1.23 — big OCR corrections stay searchable in the right place:** when a cataloguer moves words to another line, re-breaks lines, rewrites a whole line or types a line the OCR missed, the PDF's hidden text (and ALTO) follows: each word lands on the line it was typed on, in order, and a missing line is added between its neighbours. Undoing a correction brings back the original OCR positions.

**New in v1.22 — change PCs mid-month:** in the Lexi account portal, *Change PCs* adds PCs straight away for a payment covering only the days left of the period (1 PC added with 21 of 31 days left = $13.55), or removes PCs from the next payment. The app needs no update.

**New in v1.21 — metadata and summaries overnight:** select many items in the library and choose *AI overnight (½ price) → Suggest metadata*. By the next day each item has AI suggestions for its title, dates, languages and subjects, plus a Khmer and an English summary, at half the usual credits. A cataloguer reviews them on the item's Metadata tab; nothing is saved until they use a suggestion and save. The Processing queue lists the items waiting for review.

**New in v1.20 — faster screens on hub stations:** the library, page strips and page views load small previews that the hub makes once, and each station keeps the images it has shown, so the same page isn't downloaded again. Cached images still show when the hub is down. Settings → Lexi Hub shows how much is kept and can clear it.

**New in v1.19 — scanning goes on when the Lexi Hub is down:** on a hub station, USB-camera pages are kept on the PC first, like phone and tethered shots. If the hub can't be reached, the station switches to capture-only mode: start new items (provisional, no accession number yet) and scan them. When the hub is back, the items and pages go to it in order, the hub gives the accession numbers, keeps when each page was really taken, and warns when an item looks like one already in the archive.

**New in v1.18 — account email:** a new Lexi account gets a link to confirm its email, and a forgotten password can be reset by email (Settings → Licence → *Forgot your password?*). Payments send a receipt, and a declined monthly payment sends a warning.

**New in v1.17 — overnight AI at half price:** select items in the library and choose *AI check overnight (½ price)*. The AI checks every page's Khmer OCR within a day for half the credits; you review its suggestions page by page on each item (OCR tab), and the Processing queue lists the jobs.

**New in v1.16 — updates without internet:** scan PCs that work through a Lexi Hub get new versions from the hub, so they need no internet. The hub downloads each new version by itself (or takes it from a USB stick), and every installer is still checked against Lexi Core's signature on the PC.

**New in v1.15 — Pro by subscription:** Free needs no account. For Pro, create a Lexi account and subscribe at account.lexicoretech.com (pay monthly with your saved ABA account or card, or yearly), then sign in with that email in Settings → Licence on each PC. Each PC signed in uses one seat; sign a PC out in the app or the portal to use the seat elsewhere. Pro renews by itself and keeps working a week offline. Institutions that pay by invoice still get a licence file.

**New in v1.14 — authors from eLibrary (optional):** with the eLibrary address and token in Settings, Authorities → *Authors from eLibrary* brings in the authors kept in eLibrary admin (and refreshes them daily). Typing a creator suggests them, a tick shows which names are linked, and the export tells the eLibrary which existing author each item belongs to, so the same author is never created twice. Without an eLibrary, nothing changes. Free.

**New in v1.13 — Free and Pro:** one app, two plans. **Free** scans with every camera, enhances, runs Khmer + English OCR, makes PDFs and exports to Lexi eLibrary. **Pro** adds AI, several PCs on one archive, MARC21/BIBFRAME/EAD3, archival masters, QC with a second reviewer, arrangement, backup copies and 3D. A licence file from Lexi Core unlocks Pro (Settings → Licence) and works offline. Free never locks your own work away: originals, history and a full export always work.

**AI (Pro, Gemini):** suggested catalogue fields, a check of each page's Khmer/English OCR against the page image, and Khmer + English summaries. Lexi Core runs the AI service, so there is no key to enter. Each job shows its cost in credits before it starts; Pro includes a monthly allowance and top-ups are available. Closed and restricted items are never sent, and nothing is saved without your review.

**Automatic updates:** new versions download quietly and install when you close the app, never in the middle of work (Settings → Updates: automatic, notify only, or off).

**New in v1.12:** two PCs can no longer overwrite each other's work on the same item. While one PC has an item open, the others can look at it but not change it, and they see who is working on it; the Library shows which items are in use elsewhere. An item left open frees itself after 5 minutes, or a colleague can take it over on purpose.
