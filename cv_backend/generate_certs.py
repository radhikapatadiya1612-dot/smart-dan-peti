import os
import sys
import socket
import datetime
import ipaddress
from pathlib import Path

from cryptography import x509
from cryptography.x509.oid import NameOID, ExtendedKeyUsageOID
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa


def get_active_local_ips():
    ips = {"127.0.0.1"}
    try:
        # Primary outbound interface IP
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        ips.add(s.getsockname()[0])
        s.close()
    except Exception:
        pass

    try:
        hostname = socket.gethostname()
        for info in socket.getaddrinfo(hostname, None, socket.AF_INET):
            ip = info[4][0]
            if not ip.startswith("169.254."):
                ips.add(ip)
    except Exception:
        pass

    return sorted(ips)


def ensure_certificates(certs_dir: Path, force_regen: bool = False):
    certs_dir.mkdir(parents=True, exist_ok=True)
    ca_key_path = certs_dir / "ca.key"
    ca_crt_path = certs_dir / "ca.crt"
    srv_key_path = certs_dir / "server.key"
    srv_crt_path = certs_dir / "server.crt"

    local_ips = get_active_local_ips()

    # 1. Load or create persistent 10-year Local Root CA
    if ca_key_path.exists() and ca_crt_path.exists() and not force_regen:
        ca_key = serialization.load_pem_private_key(ca_key_path.read_bytes(), password=None)
        ca_crt = x509.load_pem_x509_certificate(ca_crt_path.read_bytes())
    else:
        ca_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        ca_subject = x509.Name([
            x509.NameAttribute(NameOID.COUNTRY_NAME, "IN"),
            x509.NameAttribute(NameOID.ORGANIZATION_NAME, "Smart Dan Peti Trust"),
            x509.NameAttribute(NameOID.COMMON_NAME, "Smart Dan Peti Local Root CA"),
        ])
        now = datetime.datetime.now(datetime.timezone.utc)
        ca_crt = (
            x509.CertificateBuilder()
            .subject_name(ca_subject)
            .issuer_name(ca_subject)
            .public_key(ca_key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - datetime.timedelta(days=1))
            .not_valid_after(now + datetime.timedelta(days=3650))
            .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
            .add_extension(
                x509.KeyUsage(
                    digital_signature=True,
                    content_commitment=False,
                    key_encipherment=False,
                    data_encipherment=False,
                    key_agreement=False,
                    key_cert_sign=True,
                    crl_sign=True,
                    encipher_only=False,
                    decipher_only=False,
                ),
                critical=True,
            )
            .add_extension(x509.SubjectKeyIdentifier.from_public_key(ca_key.public_key()), critical=False)
            .sign(ca_key, hashes.SHA256())
        )
        ca_key_path.write_bytes(
            ca_key.private_bytes(
                encoding=serialization.Encoding.PEM,
                format=serialization.PrivateFormat.TraditionalOpenSSL,
                encryption_algorithm=serialization.NoEncryption(),
            )
        )
        ca_crt_path.write_bytes(ca_crt.public_bytes(serialization.Encoding.PEM))

    # 2. Check if existing server.crt already contains all current local IPs
    needs_server_cert = force_regen or not (srv_key_path.exists() and srv_crt_path.exists())
    if not needs_server_cert:
        try:
            existing = x509.load_pem_x509_certificate(srv_crt_path.read_bytes())
            san = existing.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
            existing_ips = {str(ip) for ip in san.get_values_for_type(x509.IPAddress)}
            if not set(local_ips).issubset(existing_ips):
                needs_server_cert = True
        except Exception:
            needs_server_cert = True

    if needs_server_cert:
        srv_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        primary_ip = next((ip for ip in local_ips if ip != "127.0.0.1"), "127.0.0.1")

        srv_subject = x509.Name([
            x509.NameAttribute(NameOID.COUNTRY_NAME, "IN"),
            x509.NameAttribute(NameOID.ORGANIZATION_NAME, "Smart Dan Peti"),
            x509.NameAttribute(NameOID.COMMON_NAME, primary_ip),
        ])

        san_entries = [x509.DNSName("localhost"), x509.DNSName("smartdanpeti.local")]
        for ip_str in local_ips:
            try:
                san_entries.append(x509.IPAddress(ipaddress.ip_address(ip_str)))
            except ValueError:
                pass

        now = datetime.datetime.now(datetime.timezone.utc)
        srv_crt = (
            x509.CertificateBuilder()
            .subject_name(srv_subject)
            .issuer_name(ca_crt.subject)
            .public_key(srv_key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - datetime.timedelta(days=1))
            .not_valid_after(now + datetime.timedelta(days=825))
            .add_extension(x509.SubjectAlternativeName(san_entries), critical=False)
            .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
            .add_extension(
                x509.KeyUsage(
                    digital_signature=True,
                    content_commitment=False,
                    key_encipherment=True,
                    data_encipherment=False,
                    key_agreement=False,
                    key_cert_sign=False,
                    crl_sign=False,
                    encipher_only=False,
                    decipher_only=False,
                ),
                critical=True,
            )
            .add_extension(
                x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]),
                critical=False,
            )
            .add_extension(
                x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_crt.public_key()),
                critical=False,
            )
            .sign(ca_key, hashes.SHA256())
        )

        srv_key_path.write_bytes(
            srv_key.private_bytes(
                encoding=serialization.Encoding.PEM,
                format=serialization.PrivateFormat.TraditionalOpenSSL,
                encryption_algorithm=serialization.NoEncryption(),
            )
        )
        srv_crt_path.write_bytes(srv_crt.public_bytes(serialization.Encoding.PEM))

    return {
        "ca_crt": str(ca_crt_path),
        "server_crt": str(srv_crt_path),
        "server_key": str(srv_key_path),
        "ips": local_ips,
    }


if __name__ == "__main__":
    project_root = Path(__file__).resolve().parent.parent
    certs_dir = project_root / "certs"
    info = ensure_certificates(certs_dir)
    print(f"[SSL] Certificates ready for IPs: {', '.join(info['ips'])}")
    print(f"[SSL] Server Cert : {info['server_crt']}")
    print(f"[SSL] Root CA     : {info['ca_crt']}")
