# NAS Organizer

Automated photo and document management for a Synology NAS.

Organises photos into `Year/Month` folders using EXIF metadata, deduplicates using MD5 + perceptual hashing, detects screenshots, and emails a weekly HTML report with thumbnails for human approval before any files are removed.

## What it does

| Step | When | Script |
|------|------|--------|
| Sync MacBooks → NAS | Daily 2am (LaunchAgent) | `sync/sync_mac_to_nas.sh` |
| iPhone → NAS | Continuous (Synology Photos app) | _(app handles it)_ |
| Organize photos into `Year/Month` | Weekly Sunday 1am | `organize_photos.py` |
| Organize docs into `Year/Type` | Weekly Sunday 1am | `organize_docs.py` |
| Find exact + near-duplicate photos | Weekly Sunday 1am | `deduplicate.py` |
| Detect screenshots | Weekly Sunday 1am | `detect_screenshots.py` |
| Email HTML report | Weekly Sunday 1am | `weekly_run.py` |
| Execute approved deletions | Manual (after email) | `confirm_deletions.py` |

Nothing is ever deleted without explicit human approval — files are soft-deleted to `/volume1/Trash/` with 30-day retention.

---

## Requirements

- Synology NAS running DSM 7.x
- Python 3.8+ (install via Synology Package Center)
- macOS on each laptop for the sync LaunchAgent
- Synology Photos iOS app for iPhone auto-upload
- Gmail account with an [App Password](https://myaccount.google.com/apppasswords) for email reports

---

## NAS Setup

### 1. Enable SSH & SFTP
Control Panel → Terminal & SNMP → Enable SSH  
Control Panel → File Services → FTP → Enable SFTP service

### 2. Install Python 3
Synology Package Center → search "Python 3" → Install

### 3. Create required directories
```bash
ssh nas-user@nas.local
sudo mkdir -p /volume1/Photos /volume1/Documents
sudo mkdir -p /volume1/Staging/Photos /volume1/Staging/Docs
sudo mkdir -p /volume1/Trash
sudo chown -R nas-user:users /volume1/Photos /volume1/Documents \
    /volume1/Staging /volume1/Trash
```

### 4. Upload the scripts
```bash
scp -O -r nas-organizer/ nas-user@nas.local:/volume1/scripts/
```

### 5. Create virtual environment & install dependencies
```bash
ssh nas-user@nas.local
cd /volume1/scripts/nas-organizer
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

### 6. Configure
```bash
cp config.yaml.example config.yaml
nano config.yaml
```
Fill in:
- `nas.iphone_photos` — your Synology username in the path
- `email.sender` / `email.recipient` — your Gmail address
- `email.sender_password` — 16-char Gmail App Password, **no spaces**

### 7. Test email
```bash
cd /volume1/scripts/nas-organizer
.venv/bin/python3 weekly_run.py --test-email
```

### 8. Schedule the weekly job
DSM → Control Panel → Task Scheduler → Create → Scheduled Task → User-defined script

| Field | Value |
|---|---|
| Task name | NAS Weekly Organizer |
| User | your NAS username |
| Schedule | Weekly, Sunday, 01:00 |
| Command | `/volume1/scripts/nas-organizer/.venv/bin/python3 /volume1/scripts/nas-organizer/weekly_run.py` |

---

## Mac Setup (repeat for each MacBook)

### 1. Copy the sync script
```bash
mkdir -p ~/bin
cp sync/sync_mac_to_nas.sh ~/bin/
chmod +x ~/bin/sync_mac_to_nas.sh
```

### 2. Edit the script
```bash
nano ~/bin/sync_mac_to_nas.sh
```
Set `NAS_HOST` (e.g. `nas.local` or your NAS IP) and `NAS_USER`.

### 3. Set up passwordless SSH
```bash
ssh-keygen -t ed25519 -C "nas-sync"
ssh-copy-id -i ~/.ssh/id_ed25519.pub nas-user@nas.local
```

### 4. Install the LaunchAgent
Edit `sync/com.nas.sync.plist` — replace `YOUR_USERNAME` with your macOS username and set your Mac's name.
```bash
cp sync/com.nas.sync.plist ~/Library/LaunchAgents/
launchctl load ~/Library/LaunchAgents/com.nas.sync.plist
```

### 5. Test the sync
```bash
~/bin/sync_mac_to_nas.sh MacBook-Personal
# Logs: ~/Library/Logs/nas-sync.log
```

---

## iPhone Setup

1. Install **Synology Photos** from the App Store
2. Open app → Settings → **Auto Upload → Enable**
3. Enable **Upload on Wi-Fi only**

---

## First-time bulk import

Run these on the NAS via SSH to organise an existing photo library before the weekly schedule takes over:

```bash
ssh nas-user@nas.local
cd /volume1/scripts/nas-organizer

# Dry-run first — verify dates and paths look correct
.venv/bin/python3 organize_photos.py --dry-run /volume1/your-existing-photos

# Run for real (copies — originals stay in place)
.venv/bin/python3 organize_photos.py /volume1/your-existing-photos

# Find duplicates across the organised library
.venv/bin/python3 deduplicate.py

# Detect screenshots
.venv/bin/python3 detect_screenshots.py

# Send review email (no file changes)
.venv/bin/python3 weekly_run.py --test-email

# Preview what would be deleted
.venv/bin/python3 confirm_deletions.py --dry-run

# Execute (moves to Trash, not permanent)
.venv/bin/python3 confirm_deletions.py --run
```

---

## Weekly workflow

1. Every Sunday at 1am the NAS runs `weekly_run.py` automatically
2. You receive an HTML email with thumbnail previews of duplicates and screenshots
3. SSH in and approve:
```bash
# Delete all pending (duplicates + screenshots)
.venv/bin/python3 confirm_deletions.py --run

# Or keep screenshots for manual review
.venv/bin/python3 confirm_deletions.py --run --skip-type screenshots

# Preview first
.venv/bin/python3 confirm_deletions.py --dry-run
```
4. Files go to `/volume1/Trash/YYYY-MM-DD/` and are auto-purged after 30 days

---

## Folder structure

```
NAS/
  Photos/
    2022/
      01-January/
      06-June/
    2023/
      ...
  Documents/
    2023/
      PDF/
      Word/
      Spreadsheet/
  Staging/
    Photos/
      MacBook-Personal/
      MacBook-Work/
    Docs/
      MacBook-Personal/
  Trash/
    2025-05-01/
    2025-05-08/
```

---

## Troubleshooting

| Error | Fix |
|---|---|
| `PermissionError: /volume1/Photos` | `sudo mkdir -p /volume1/Photos && sudo chown -R nas-user:users /volume1/Photos` |
| `subsystem request failed` on scp | Use `scp -O` or enable SFTP in DSM File Services |
| `pip3 not found` | Use `python3 -m pip install ...` or create a venv first |
| `UnicodeEncodeError` on email login | Remove all spaces from the Gmail App Password in config.yaml |
| Script slow on duplicate check | Wait for "Building destination hash cache" — it speeds up after the one-time scan |
| Photos showing `mtime` instead of `exif` | EXIF was stripped during export — mtime is preserved from the original and is correct |

---

## License

MIT
