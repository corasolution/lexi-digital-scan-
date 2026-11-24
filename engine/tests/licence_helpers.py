"""Sign test licences with the TEST key (tests/licence_test_key.py)."""
import base64
import datetime as dt
import json

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from licence_test_key import TEST_PRIVATE


def canonical(doc):
    return json.dumps({k: v for k, v in doc.items() if k != "sig"}, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False).encode()


def make(apps=None, days=365, pcs=5, lid="LXL-TEST-0001", features=None, credits=5000):
    exp = (dt.date.today() + dt.timedelta(days=days)).isoformat()
    apps = apps if apps is not None else {"lexi-digital-scan": {"plan": "pro", "pcs": pcs, "expires": exp,
                                                                "features": features or ["*"],
                                                                "ai_credits_month": credits}}
    doc = {"lexi_licence": 1, "id": lid, "issued": dt.date.today().isoformat(),
           "customer": {"id": "test", "name": "Test Ministry"}, "apps": apps}
    k = Ed25519PrivateKey.from_private_bytes(base64.b64decode(TEST_PRIVATE))
    doc["sig"] = base64.b64encode(k.sign(canonical(doc))).decode()
    return doc


def make_signer(days=120, max_days=40, apps=("lexi-digital-scan", "lexi-digital-scan-3d"), root=None):
    """An online signing key + the certificate the root key gives it (scripts/issue-licence.py --signer)."""
    from cryptography.hazmat.primitives import serialization as S

    sk = Ed25519PrivateKey.generate()
    cert = {"lexi_signer": 1, "id": "LXS-TEST", "issued": dt.date.today().isoformat(),
            "expires": (dt.date.today() + dt.timedelta(days=days)).isoformat(), "max_days": max_days, "apps": list(apps),
            "pub": base64.b64encode(sk.public_key().public_bytes(S.Encoding.Raw, S.PublicFormat.Raw)).decode()}
    rk = root or Ed25519PrivateKey.from_private_bytes(base64.b64decode(TEST_PRIVATE))
    cert["sig"] = base64.b64encode(rk.sign(canonical(cert))).decode()
    seed = base64.b64encode(sk.private_bytes(S.Encoding.Raw, S.PrivateFormat.Raw, S.NoEncryption())).decode()
    return cert, seed, sk


def make_sub(cert, sk, install, days=30, issued=None, pcs=2):
    """A subscription licence as the account service signs it."""
    issued = issued or dt.date.today()
    doc = {"lexi_licence": 1, "id": "LXS-dtest", "issued": issued.isoformat(), "customer": {"id": "school", "name": "School"},
           "account": "it@school.edu.kh", "device": "dtest", "install": install, "signer": cert,
           "apps": {"lexi-digital-scan": {"plan": "pro", "pcs": pcs, "expires": (issued + dt.timedelta(days=days)).isoformat(),
                                          "features": ["*"], "ai_credits_month": 5000}}}
    doc["sig"] = base64.b64encode(sk.sign(canonical(doc))).decode()
    return doc
