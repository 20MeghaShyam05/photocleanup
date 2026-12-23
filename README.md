# PhotoClean

PhotoClean scans a folder of photos, finds duplicates, near-identical shots and blurry photos, and
lets you choose what goes. It runs on your own computer. Photos are never uploaded.

**Nothing is permanently deleted.** Photos you remove move to a quarantine folder named
`.photoclean-quarantine` inside the scanned folder. You can undo any batch from History. They go to
the system trash only when you choose Empty quarantine.

## Download and run

You need **Python 3.11 or newer**. Nothing else: the web page is already built and included, so
Node.js is not needed to run the app.

### 1. Get the code

Either click the green **Code** button on GitHub and choose **Download ZIP**, then unzip it, or use
Git:

```
git clone https://github.com/20MeghaShyam05/photocleanup.git
```

### 2. Install and start

**Windows**

1. Install Python from [python.org](https://www.python.org/downloads/). In the installer, tick
   **Add python.exe to PATH**.
2. Open the downloaded `photocleanup` folder (`photocleanup-main` if you used Download ZIP) and double-click **`Install PhotoClean.bat`**. It sets up
   PhotoClean for your Windows user (in `%USERPROFILE%\.photoclean-venv`). This downloads about 1 GB
   of libraries and takes a few minutes. You only do this once.
3. Double-click **`Start PhotoClean.bat`** whenever you want to use the app. Your browser opens by
   itself. Keep the black window open while you use PhotoClean; close it to stop the app.

The folder picker shows your Pictures, Desktop and Downloads folders and every drive, including
external hard disks.

**macOS and Linux**

In a terminal, inside the downloaded folder:

```
python3 -m venv ~/.photoclean-venv
~/.photoclean-venv/bin/pip install ./backend rawpy
~/.photoclean-venv/bin/photoclean
```

Run the last line again whenever you want to use the app. On Linux, add
`--extra-index-url https://download.pytorch.org/whl/cpu` to the `pip install` line to get the much
smaller version of PyTorch without graphics card libraries.

If you use [pipx](https://pipx.pypa.io), `pipx install ./backend` followed by `photoclean` works too.

### 3. Updating

Download the new version (or `git pull`) and run the install step again: `Install PhotoClean.bat`
on Windows, or the `pip install` line on macOS and Linux. Close PhotoClean first.

### Good to know

- The first scan downloads the model that finds similar photos (about 600 MB, once). That download
  is the only time PhotoClean uses the internet. Without it, everything except similar photos works.
- The app runs only on your computer, at an address like `http://127.0.0.1:8765`. It cannot be
  reached from other computers, and your photos are never uploaded.
- `rawpy` (installed above) lets PhotoClean read camera RAW files. Without it, RAW files are kept but
  not analyzed.

## Use

1. Choose a folder and press Scan folder. A scan only reads.
2. Summary shows what was found. Apply automatic actions moves exact copies and clearly blurry
   photos. Everything else waits for you.
3. In Review, go through the groups. Press `?` for the keyboard shortcuts: `K` keep, `D` delete,
   `B` keep best only, `Enter` next group, `Z` undo. **Keep best in all groups…** does the same as
   `B` for every group of the tab at once (groups you already reviewed are left alone unless you
   tick the box), and `Z` undoes it in one step.
   In the Blurry tab, click photos to select them (click again to deselect, Shift-click for a
   range), then press Delete or Keep to mark them.
4. Press Apply to move what you marked. Apply moves every photo marked for deletion (✕) in all
   tabs together; selected photos that are not marked stay where they are.

Try a small folder first. Blurry limits depend on your camera, and you can change them in Settings,
which shows the effect before you save.

## Command line

| Command | What it does |
| --- | --- |
| `photoclean` | Starts the app and opens the browser |
| `photoclean scan FOLDER --report report.html` | Scans and writes a report |
| `photoclean apply SCAN_ID` | Moves exact copies and clearly blurry photos to quarantine |
| `photoclean history` | Lists what was moved |
| `photoclean undo BATCH_ID` | Puts a batch back |
| `photoclean calibrate FOLDER --labels labels.csv` | Finds limits that suit your photos |

`labels.csv` has the columns `path,label`. The label is `sharp`, `blurry`, or any name shared by
photos that belong together.

## Where things are

Settings and the database are in the app data folder of your system, thumbnails and the model in the
cache folder, and logs in the log folder. Set `PHOTOCLEAN_HOME` to keep all of them in one place.

## Develop

```
cd backend
pip install -e ".[dev]"
pytest -n auto              # tests on generated photos
pytest -m clip              # with the real model
pytest -m benchmark -s      # speed and memory targets; builds a library of 100,000 photos
ruff check . && mypy

cd ../frontend
npm ci
npm test
npm run build               # writes backend/photoclean/static
npx playwright install chromium && npm run e2e
```

Never point the tests at real photos. [SPEC.md](SPEC.md) is the source of truth;
[DECISIONS.md](DECISIONS.md) records choices and measurements.
