"""Licences commerciales (signature Ed25519).

- Le vendeur (MSMotorsport06) génère une paire de clés une seule fois :
  `ecutech license keygen` → la clé privée reste chez le vendeur
  (vendor_keys/, jamais distribuée), la clé publique est copiée dans le
  paquet (ecutech/license_pub.pem) et active le contrôle des licences.
- Pour chaque client : `ecutech license issue --name "Client" --days 365
  --tier pro [--machine ID]` produit une clé de licence texte.
- Le client l'active : `ecutech license activate CLE` (ou via l'interface).

Tant qu'aucune clé publique n'est embarquée (build de développement), toutes
les fonctions sont débloquées.
"""
from __future__ import annotations

import base64
import hashlib
import json
import platform
import time
import uuid
from pathlib import Path
from typing import Optional

PKG_DIR = Path(__file__).parent
PUB_PATH = PKG_DIR / "license_pub.pem"
USER_DIR = Path.home() / ".ecutech"
LICENSE_PATH = USER_DIR / "license.key"

TIERS = {
    "demo": {"scan", "view"},
    "standard": {"scan", "view", "edit", "export", "solutions", "mappack"},
    "pro": {"scan", "view", "edit", "export", "solutions", "mappack", "ai", "checksum"},
}


def machine_id() -> str:
    raw = f"{platform.node()}|{uuid.getnode()}|{platform.system()}"
    return hashlib.sha256(raw.encode()).hexdigest()[:16].upper()


def _b64(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).decode().rstrip("=")


def _unb64(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def keygen(out_dir: str | Path = "vendor_keys", install_public: bool = True) -> Path:
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from cryptography.hazmat.primitives import serialization
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    key = Ed25519PrivateKey.generate()
    priv = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                             serialization.NoEncryption())
    pub = key.public_key().public_bytes(serialization.Encoding.PEM,
                                        serialization.PublicFormat.SubjectPublicKeyInfo)
    (out / "license_private.pem").write_bytes(priv)
    (out / "license_pub.pem").write_bytes(pub)
    if install_public:
        PUB_PATH.write_bytes(pub)
    return out


def issue(private_key_path: str | Path, name: str, days: int = 365, tier: str = "pro",
          machine: Optional[str] = None) -> str:
    from cryptography.hazmat.primitives import serialization
    key = serialization.load_pem_private_key(Path(private_key_path).read_bytes(), password=None)
    payload = dict(product="ecutech", name=name, tier=tier, issued=int(time.time()),
                   expires=int(time.time() + days * 86400) if days > 0 else 0, machine=machine or "")
    body = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode()
    sig = key.sign(body)
    return f"ECUT-{_b64(body)}.{_b64(sig)}"


def verify(token: str, pub_pem: Optional[bytes] = None) -> dict:
    from cryptography.hazmat.primitives import serialization
    from cryptography.exceptions import InvalidSignature
    pub_pem = pub_pem or (PUB_PATH.read_bytes() if PUB_PATH.exists() else None)
    if pub_pem is None:
        return dict(valid=True, tier="pro", name="Build développeur", dev=True)
    try:
        token = token.strip()
        if not token.startswith("ECUT-"):
            raise ValueError
        body_b64, sig_b64 = token[5:].split(".", 1)
        body, sig = _unb64(body_b64), _unb64(sig_b64)
        serialization.load_pem_public_key(pub_pem).verify(sig, body)
        payload = json.loads(body)
    except (ValueError, InvalidSignature, json.JSONDecodeError):
        return dict(valid=False, tier="demo", reason="Clé de licence invalide")
    if payload.get("product") != "ecutech":
        return dict(valid=False, tier="demo", reason="Licence d'un autre produit")
    if payload.get("expires") and payload["expires"] < time.time():
        return {**payload, "valid": False, "tier": "demo", "reason": "Licence expirée"}
    if payload.get("machine") and payload["machine"] != machine_id():
        return {**payload, "valid": False, "tier": "demo", "reason": "Licence liée à un autre poste"}
    return dict(valid=True, **payload)


def activate(token: str) -> dict:
    res = verify(token)
    if res.get("valid"):
        USER_DIR.mkdir(parents=True, exist_ok=True)
        LICENSE_PATH.write_text(token.strip())
    return res


def status() -> dict:
    if not PUB_PATH.exists():
        return dict(valid=True, tier="pro", name="Build développeur", dev=True, machine=machine_id(),
                    features=sorted(TIERS["pro"]))
    token = LICENSE_PATH.read_text() if LICENSE_PATH.exists() else ""
    res = verify(token) if token else dict(valid=False, tier="demo", reason="Aucune licence activée")
    res["machine"] = machine_id()
    res["features"] = sorted(TIERS.get(res.get("tier", "demo"), TIERS["demo"]))
    return res


def allowed(feature: str) -> bool:
    return feature in status()["features"]
