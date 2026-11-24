#!/usr/bin/env python3
"""Issue a signed Lexi licence (run by Lexi Core on the machine that holds the licence key).

  scripts/issue-licence.py --key ~/.lexi/licence.key --id LXL-2026-0001 --customer mot \
      --name "Ministry of Transport" --app lexi-digital-scan:pro:5:2027-11-30:5000 [--app lexi-ereader:pro:20:2027-11-30:0] \
      > mot.lexilic
  scripts/issue-licence.py --new-key ~/.lexi/licence.key      # once: prints the PUBLIC key for builds

  # subscriptions: certify the account service's ONLINE key (every ~4 months; the root key stays offline)
  scripts/issue-licence.py --key ~/.lexi/licence.key --signer --signer-days 120 --max-days 40 \
      --signer-apps lexi-digital-scan,lexi-digital-scan-3d > signer.json
  #   → {"cert": {...}, "private_key": "..."}:  wrangler secret put SIGNER_CERT  (the cert JSON)
  #                                             wrangler secret put SIGNER_KEY   (private_key), then delete signer.json

--app  <app_id>:<plan>:<pcs>:<expires YYYY-MM-DD>:<AI credits per month per PC>[:<feature,feature>]  (features default *)
Plans: pro, trial (trial = the same features, short expiry). Keep the private key offline + backed up:
it signs licences for EVERY Lexi app.
"""
import argparse, base64, datetime as dt, json, os, sys
from pathlib import Path
from cryptography.hazmat.primitives import serialization as S
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey


def canonical(doc):
    return json.dumps({k: v for k, v in doc.items() if k != "sig"}, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False).encode()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--key"); ap.add_argument("--new-key"); ap.add_argument("--private-b64", help=argparse.SUPPRESS)
    ap.add_argument("--id"); ap.add_argument("--customer"); ap.add_argument("--name")
    ap.add_argument("--app", action="append", default=[])
    ap.add_argument("--signer", action="store_true", help="make a NEW online signing key + its certificate")
    ap.add_argument("--signer-days", type=int, default=120)
    ap.add_argument("--max-days", type=int, default=40)
    ap.add_argument("--signer-apps", default="")
    a = ap.parse_args()
    if a.new_key:
        p = Path(a.new_key).expanduser()
        if p.exists():
            sys.exit(f"{p} exists — never overwrite a licence key")
        k = Ed25519PrivateKey.generate()
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(base64.b64encode(k.private_bytes(S.Encoding.Raw, S.PrivateFormat.Raw, S.NoEncryption())))
        os.chmod(p, 0o600)
        print(base64.b64encode(k.public_key().public_bytes(S.Encoding.Raw, S.PublicFormat.Raw)).decode())
        return
    raw = a.private_b64 or Path(a.key).expanduser().read_text().strip()
    k = Ed25519PrivateKey.from_private_bytes(base64.b64decode(raw))
    if a.signer:
        if a.max_days > 60 or a.signer_days > 366:
            sys.exit("keep online licences short: --max-days ≤ 60 and --signer-days ≤ 366")
        sk = Ed25519PrivateKey.generate()
        today = dt.date.today()
        cert = {"lexi_signer": 1, "id": "LXS-" + today.strftime("%Y%m%d") + "-" + os.urandom(3).hex(),
                "pub": base64.b64encode(sk.public_key().public_bytes(S.Encoding.Raw, S.PublicFormat.Raw)).decode(),
                "issued": today.isoformat(), "expires": (today + dt.timedelta(days=a.signer_days)).isoformat(),
                "max_days": a.max_days, "apps": [x for x in a.signer_apps.split(",") if x]}
        cert["sig"] = base64.b64encode(k.sign(canonical(cert))).decode()
        print(json.dumps({"cert": cert, "private_key": base64.b64encode(
            sk.private_bytes(S.Encoding.Raw, S.PrivateFormat.Raw, S.NoEncryption())).decode()}, indent=1))
        return
    apps = {}
    for spec in a.app:
        parts = spec.split(":")
        app, plan, pcs, exp, credits = parts[:5]
        dt.date.fromisoformat(exp)
        apps[app] = {"plan": plan, "pcs": int(pcs), "expires": exp, "ai_credits_month": int(credits),
                     "features": parts[5].split(",") if len(parts) > 5 else ["*"]}
    doc = {"lexi_licence": 1, "id": a.id, "issued": dt.date.today().isoformat(),
           "customer": {"id": a.customer, "name": a.name}, "apps": apps}
    doc["sig"] = base64.b64encode(k.sign(canonical(doc))).decode()
    print(json.dumps(doc, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
