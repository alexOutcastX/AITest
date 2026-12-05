# Host Nifty Analyst on Oracle Cloud (Always Free)

You end up with `https://yourname.duckdns.org`: a PIN-protected app on your
phone that works on mobile data, with the server running all day for free.

About 20 minutes, once.

## 1. Create the VM

Oracle Cloud console → **Compute → Instances → Create instance**

| Setting | Choose |
|---|---|
| Image | **Canonical Ubuntu 24.04** |
| Shape | **Ampere → VM.Standard.A1.Flex**, 1 OCPU, 6 GB (Always Free). If it says *out of capacity*, try another availability domain or use **VM.Standard.E2.1.Micro** (also free; enough for this app) |
| Networking | keep the default VCN and **assign a public IPv4 address** |
| SSH keys | **Save private key** (you need it to log in) |

Note the **public IP** once it's running.

## 2. Open ports 80 and 443 in Oracle's network

**Networking → Virtual cloud networks →** your VCN **→ Security Lists → Default Security List → Add Ingress Rules**, twice:

| Source CIDR | IP protocol | Destination port |
|---|---|---|
| `0.0.0.0/0` | TCP | `80` |
| `0.0.0.0/0` | TCP | `443` |

(Port 80 is only used by Let's Encrypt to issue the HTTPS certificate. The app itself is served over 443.)

## 3. Free domain name (DuckDNS)

1. Go to <https://www.duckdns.org>, sign in, create a subdomain such as `yourname`.
2. Put the VM's public IP in **current ip** and press **update ip**.

You now have `yourname.duckdns.org` pointing at your VM. HTTPS needs a domain
name; a bare IP address can't get a certificate.

## 4. Install

From your computer (on Windows use PowerShell; on Android you can use the Termux app):

```bash
ssh -i path/to/private.key ubuntu@<public-ip>
```

On the VM:

```bash
sudo apt-get update && sudo apt-get install -y git
git clone -b ccr-6b3825d9-vrfu6u https://github.com/alexOutcastX/AITest.git
sudo bash AITest/nifty-analyst/deploy/oracle/setup.sh yourname.duckdns.org
```

The script installs everything, opens the VM's own firewall and starts the app
with HTTPS. At the end it prints **your PIN** and the redirect URLs.

## 5. Add your broker keys

```bash
sudo nano /opt/nifty-analyst/.env        # fill in Zerodha and/or Dhan, save with Ctrl+O, exit with Ctrl+X
sudo systemctl restart nifty-analyst
```

Register the redirect URL with your broker:

* **Zerodha** (developers.kite.trade → your app): `https://yourname.duckdns.org/kite/callback`
* **Dhan** API key (web.dhan.co → DhanHQ Trading APIs): `https://yourname.duckdns.org/dhan/callback`. Not needed if you paste access tokens instead.

## 6. On your phone

1. Open `https://yourname.duckdns.org` in Chrome (Android) or Safari (iPhone) and enter the PIN.
2. Menu → **Add to Home screen**.
3. Tap the broker button (top right), pick Zerodha or Dhan, and log in.

**Every trading morning:** open the app and log in, because broker logins expire
overnight. At 08:45 IST the app also reloads instruments, so the new weekly
expiry is picked up automatically.

## Everyday commands (on the VM)

| What | Command |
|---|---|
| Live logs | `journalctl -u nifty-analyst -f` |
| Restart | `sudo systemctl restart nifty-analyst` |
| Update to the latest code | `cd ~/AITest && git pull && sudo bash nifty-analyst/deploy/oracle/setup.sh yourname.duckdns.org` |
| Change PIN | edit `ACCESS_PIN` in `/opt/nifty-analyst/.env`, then restart |
| Accuracy test | `cd /opt/nifty-analyst && sudo -u nifty .venv/bin/python -m analyst.backtest --source kite` (or `dhan`) |

## Good to know

* **Idle reclamation.** Oracle may reclaim *Always Free* VMs that stay nearly idle for 7 days, and this app is light. To be safe, upgrade the account to **Pay As You Go** (Billing → Upgrade). You still pay nothing while you stay within the free limits, and idle reclamation no longer applies.
* **If the public IP changes** (for example after recreating the VM), update it on DuckDNS.
* **Security.** The app listens only inside the VM. Caddy serves it over HTTPS with an auto-renewed Let's Encrypt certificate, and every page and API call needs the PIN. The service runs as an unprivileged `nifty` user that can only write to `/opt/nifty-analyst/data`.
* **The repository is public.** That's fine: your keys live only in `/opt/nifty-analyst/.env` on the VM and are never committed.
