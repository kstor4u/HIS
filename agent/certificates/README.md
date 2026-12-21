# HIS agent certificate provisioning

This procedure creates separate TLS identities for the Proxmox host agent and the ProxUI client. Run it on a trusted administration workstation, not on the Proxmox host or inside the ProxUI container. The CA private key must remain offline and must never be copied into either bundle.

## 1. Create a dedicated offline CA (once)

Use a protected workstation and an encrypted, backed-up offline location:

```bash
umask 077
openssl genpkey -algorithm RSA -pkeyopt rsa_keygen_bits:4096 -aes-256-cbc -out his-agent-ca.key
openssl req -x509 -new -key his-agent-ca.key -sha256 -days 3650 \
  -out his-agent-ca.crt -subj "/CN=HIS Agent Root CA" \
  -addext "basicConstraints=critical,CA:TRUE,pathlen:0" \
  -addext "keyUsage=critical,keyCertSign,cRLSign" \
  -addext "subjectKeyIdentifier=hash"
chmod 0600 his-agent-ca.key
```

The signing script prompts for the CA key passphrase when it signs the leaf certificates. Do not copy `his-agent-ca.key` to the Proxmox host, ProxUI CT, Git repository, or this chat.

## 2. Issue the host and client identities

Choose the actual private IPv4 address on which the Proxmox host agent will listen. Choose a unique client CN for this ProxUI installation; the CN is later placed in `HIS_ALLOWED_CLIENT_CN`.

```bash
bash agent/certificates/issue.sh \
  --ca-cert ./his-agent-ca.crt \
  --ca-key ./his-agent-ca.key \
  --server-ip <PROXMOX_PRIVATE_IPV4> \
  --client-cn proxui-production \
  --out-dir ./issued-his-agent
```

The script:
- accepts only RFC1918 IPv4 server addresses and a restricted client CN;
- checks the CA certificate, signing usage, private-key permissions, and key/certificate match;
- creates separate 3072-bit RSA server and client keys;
- signs a server certificate with an IP Subject Alternative Name and `serverAuth` EKU;
- signs a client certificate with `clientAuth` EKU and the exact requested CN;
- verifies both certificate purposes before exporting them;
- creates two output bundles with private keys mode 0600 and certificate files mode 0644;
- never exports the CA private key.

Leaf certificates expire after 397 days. Plan rotation before expiry.

## 3. Install the Proxmox host bundle

Transfer only the `proxmox-host` bundle to the Proxmox host using a trusted administrative channel:

```bash
install -d -o root -g root -m 0700 /etc/his-agent/tls
install -o root -g root -m 0644 issued-his-agent/proxmox-host/server.crt /etc/his-agent/tls/server.crt
install -o root -g root -m 0600 issued-his-agent/proxmox-host/server.key /etc/his-agent/tls/server.key
install -o root -g root -m 0644 issued-his-agent/proxmox-host/client-ca.crt /etc/his-agent/tls/client-ca.crt
```

Edit `/etc/his-agent/agent.env`:
- `HIS_ALLOWED_CLIENT_CN=proxui-production` (must match the client certificate CN exactly, and the certificate must carry the URI SAN `urn:proxui:instance:<CN>` that `issue.sh` adds; certificates issued without it are refused);
- keep `HIS_AGENT_BIND=127.0.0.1` until the firewall is prepared;
- when ready for the ProxUI CT, set `HIS_AGENT_BIND` to the intended private host IPv4 address.

The systemd installer does not enable or start the service. Do not start it until the firewall rule below is ready and the systemd sandbox has been validated on a disposable Proxmox host.

## 4. Install the ProxUI client bundle

Transfer only the `proxui-ct` bundle into the ProxUI CT:

```bash
install -d -o 1000 -g 1000 -m 0700 /opt/proxui/secrets/his-agent
install -o 1000 -g 1000 -m 0644 issued-his-agent/proxui-ct/ca.crt /opt/proxui/secrets/his-agent/ca.crt
install -o 1000 -g 1000 -m 0644 issued-his-agent/proxui-ct/client.crt /opt/proxui/secrets/his-agent/client.crt
install -o 1000 -g 1000 -m 0600 issued-his-agent/proxui-ct/client.key /opt/proxui/secrets/his-agent/client.key
```

The ProxUI backend runs as UID 1000 and checks that these files are owned by that UID, are regular non-symlink files, and that the client private key is mode 0600. Configure the following in `backend/.env` inside the ProxUI CT (replace the example address):

```dotenv
HIS_AGENT_URL=https://<PROXMOX_PRIVATE_IPV4>:9443
HIS_AGENT_ALLOWED_CIDRS=<PROXMOX_PRIVATE_IPV4>/32
HIS_AGENT_CA_FILE=/run/secrets/his-agent/ca.crt
HIS_AGENT_CERT_FILE=/run/secrets/his-agent/client.crt
HIS_AGENT_KEY_FILE=/run/secrets/his-agent/client.key
```

Restart the backend after changing the environment file. The optional Compose overlay `deployment/docker-compose.his-agent.yml` mounts the certificate directory read-only.

## 5. Firewall and first test

On the Proxmox host, permit inbound TCP/9443 only from the exact ProxUI CT IP. Do not expose this port to the Internet or to the whole LAN. Keep the listener bound to loopback until that firewall rule is in place.

After the service has been explicitly enabled and started on the disposable/pre-production host, test from the ProxUI CT:

```bash
curl --fail --silent --show-error \
  --cacert /run/secrets/his-agent/ca.crt \
  --cert /run/secrets/his-agent/client.crt \
  --key /run/secrets/his-agent/client.key \
  https://<PROXMOX_PRIVATE_IPV4>:9443/health
```

The only enabled remote operation is `status` for the fixed 13-service allowlist. Installation, reconfiguration, removal, arbitrary shell commands and HIS modes are not exposed.

## 6. Rotation and revocation

Use a unique CN per ProxUI installation. To revoke one client, remove its CN from `HIS_ALLOWED_CLIENT_CN` and restart the HIS agent; do not reuse that CN. The current agent does not implement CRL or OCSP checks. If the CA itself is compromised, replace the CA and both trust bundles.

Never commit CA keys, server keys, client keys, certificate bundles, or environment files.
