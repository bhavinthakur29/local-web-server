# TekServe Local

Share a folder on your local network and move files **both ways** between your devices. Any device with a browser can browse, download and upload. No cloud, no accounts, nothing installed on the other device.

Runs on **Windows, macOS and Linux**. Mobile and tablet support is planned for the next phase; the web interface is already phone-friendly.

## Download

Prebuilt apps are attached to each [release](../../releases/latest):

| OS | File |
|----|------|
| Windows | `TekServeLocal-Windows.zip` (unzip, run `TekServeLocal.exe`) |
| macOS | `TekServeLocal-Mac.zip` (unzip, open `TekServeLocal.app`) |
| Linux | `TekServeLocal-Linux.tar.gz` (extract, run `./TekServeLocal`) |

## Use it

1. Open TekServe Local, choose the folder to share, and pick a port and passcode (**Generate** makes a strong one).
2. Click **Start Server**, then open the URL shown (for example `http://192.168.1.20:12000/`) on any device on the same network.
3. Enter the passcode. Browse and download files, or drop files onto the page to upload them into the folder you are viewing.

Uploads never overwrite: a clashing name is saved as `report (1).pdf`. Turn off **Allow uploads** for a read-only share.

Optional switches (all off by default, remembered between runs):

- **Allow delete & rename** adds ✎ and ✕ buttons to each row. Delete removes a file or an *empty* folder (a folder with contents is refused); rename never overwrites an existing name.
- **Use HTTPS (self-signed)** encrypts traffic. A certificate is created once in your config folder and renewed automatically when your IP changes or it nears expiry. Each browser shows a one-time warning: compare the SHA-256 fingerprint in the **QR** window (or terminal) with the certificate details, then continue.
- **QR** shows the address as a QR code so a phone can open it by scanning. The passcode is never in the code; type it on the device.

### Headless mode (servers, SSH, scripts)

```bash
python -m tekserve_local serve /path/to/folder --port 12000      # prompts for the passcode
TEKSERVE_PASSCODE=mysecret python -m tekserve_local serve . --read-only
```

Options: `--host`, `--max-upload-mb`, `--read-only`, `--allow-modify`, `--https`, `--qr`. Prefer the prompt or `TEKSERVE_PASSCODE` over `--passcode`, which is visible in process lists.

### Command-line transfers

```bash
# upload (a trailing slash keeps the original filename)
curl -T photo.jpg -H "Authorization: Bearer mysecret" http://192.168.1.20:12000/
# upload into a subfolder under a new name
curl -T photo.jpg -H "Authorization: Bearer mysecret" http://192.168.1.20:12000/photos/holiday.jpg
# download
curl -O -H "Authorization: Bearer mysecret" http://192.168.1.20:12000/photos/holiday.jpg
```

## Security model

Designed for a trusted home or office network. Traffic is plain HTTP unless you enable HTTPS, and the port should never be exposed to the internet.

- Passcode login with random server-side sessions (`HttpOnly`, `SameSite=Strict` cookie); the passcode never appears in a URL or cookie.
- Five failed logins within a minute lock that address out for the rest of the window. Passcode comparison is constant-time.
- Path traversal and symlink escapes are blocked; entries linking outside the shared folder are hidden.
- Uploads are streamed to a hidden temp file and moved into place atomically, with filename sanitising (Windows-reserved names, illegal characters, length), a size limit, free-space check, and cleanup of interrupted transfers.
- Cross-site requests are refused (`Origin` check plus `SameSite=Strict`); pages ship a strict Content-Security-Policy.
- Settings are stored in your OS config folder and never include the passcode.

## Run from source

Python 3.10+. Linux also needs Tk (`sudo apt install python3-tk`).

```bash
pip install -r requirements.txt
python -m tekserve_local            # GUI
python -m unittest discover -s tests -t .
```

## Build

```bash
pip install -r requirements-build.txt
python build.py --package           # builds for the OS you run it on, into dist/
```

On Debian/Ubuntu/Mint, `packaging/build-deb.sh` then makes `dist/tekserve-local_<version>_amd64.deb` (installs with `sudo apt install ./file.deb`, with menu entry and icon).

Pushing a tag such as `v2.1.0` makes GitHub Actions test on all three OSes, build each app, and publish the release.

## Project layout

```
tekserve_local/
  cli.py        entry point: GUI by default, `serve` for headless
  gui.py        CustomTkinter control panel
  server.py     config, lifecycle, connection tracking
  handler.py    HTTP: browse, ranged downloads, streaming uploads, login
  auth.py       passcode, sessions, brute-force throttling
  safepath.py   URL-to-path resolution and filename sanitising
  fileops.py    delete and rename (no-clobber, empty folders only)
  tls.py        self-signed certificate creation and renewal
  qr.py         QR code for the server address
  pages.py      login and listing HTML (with the upload and modify UI)
  config.py     per-OS settings storage
  requestlog.py in-memory request log shown in the GUI
  netinfo.py    LAN address discovery
  assets/       app icon (png, ico, icns)
packaging/
  build-deb.sh  builds a .deb for Debian/Ubuntu/Mint from the PyInstaller output
tests/          unit and end-to-end tests
```
