# DA Media Browser

I made this for myself, because I have a large collection of blu ray concerts
that I've ripped onto my NAS.
I also have some as MKVs that have no chapters at all, just one long video.
And of course the problem with that, is finding the song you want, in the 
concert you want, is annoying.

This app uses several methods to find the chapter times and names and let you
easily listen to or watch the exact songs you want, create playlists, etc.

Your media files are never modified; the names live in
this app's own data directory.

It uses things like checking the blu ray menu and using AI to OCR the chapter
names and match them to the times. In the case of single files with chapters
but no titles, it can search MusicBrainz to get the titles and match them.

In the case of single files with no chapters and no titles, it can use AI,
MusicBrainz and web searches, as well as audio and visual scans and screenshots
of the video to determine chapter start and end times and then still work it out.

And there's a simple interface to correct any mistakes by hand, most commonly
the start of a song being a few seconds off in tracks entirely worked out
using AI tools.

> [!NOTE]
> DA Media Browser is provided as is, with no warranty or guarantee of any
> kind (see the [licence](LICENSE)). It only ever reads your media files,
> but back up anything you can't afford to lose all the same.
>
> **The AI features cost real money, and it can add up.** They're optional
> and off until you give the app an API key, and each one says roughly what
> it costs before it runs - but a large library identified with the AI is
> many requests. Use an API key with a spending limit: Nano-GPT lets you set
> a **USD per day** cap on each key in its dashboard, and since its credit
> is prepaid, keeping only a small balance on the account caps it too. The
> names and chapter times the AI finds are written by language models and
> can be wrong, even when they sound sure: look them over, and correct any
> by hand.

![DA Media Browser: a shelf of concert Blu-rays and videos as tiles, each with its cover](docs/social-preview.png)

## Requirements

External programs, installed with your package manager:

| | |
|---|---|
| `ffmpeg` / `ffprobe` | reading chapters and cover art |
| `mpv` | playback |
| `libbluray` | Blu-ray disc folders (optional) |
| GNOME Keyring or KWallet | keeping the AI's API key (optional; any Secret Service provider) |
| `python3-cryptography` | checking a `TEE/` model's attestation, in [Privacy Mode](#privacy-mode) (from source, `pip install` brings it into the virtualenv, 51.0.1 or newer; the AppImage carries it) |

```
# Debian/Ubuntu
sudo apt install ffmpeg mpv libbluray-bin
# Arch/CachyOS
sudo pacman -S ffmpeg mpv libbluray
```

The app checks for these at startup and tells you what is missing.

## Install and run

### AppImage

A single file, nothing to install. Download it from the
[Releases](https://github.com/DigitalArchon/DAMediaBrowser/releases) page, or build
it from a clone:

```
git clone https://github.com/DigitalArchon/DAMediaBrowser.git && cd DAMediaBrowser
bash packaging/appimage/build.sh     # -> dist/DAMediaBrowser-<version>-x86_64.AppImage
chmod +x dist/DAMediaBrowser-*.AppImage
./dist/DAMediaBrowser-*.AppImage
```

The build is reproducible: a given commit always makes the same AppImage,
byte for byte, whoever builds it and wherever. Each release's `.sha256`
can be checked against your own build of its tag:

```
bash packaging/appimage/verify-reproducible.sh v1.0.0rc3   # builds it twice, compares
```

That rests on every file the build downloads still being there, each checked
against the sha256 it pins: the wheels on PyPI, Debian's libraries, tagged
releases of the AppImage tools - and the Python it is built on, from
python-appimage, whose builds are replaced when CPython's next patch release
comes out. So that Python is kept on this project's v1.0.0rc1 release, and the
build fetches it from there once python-appimage no longer has it. Tags up
to v0.27.1 name python-appimage's address alone: they rebuild only while it
still has their Python.

It carries its own Python and Qt, and runs on Ubuntu 22.04 / Debian 12 /
Fedora 35 / RHEL 9 and newer (glibc 2.34+). It does **not** carry ffmpeg, mpv
or libbluray — those come from your distribution, for the reason in the
table above: mpv has to reach your machine's own audio server, GPU and
display, and a copy shipped in here would be the wrong one.

It uses your system's CA certificates for the things it fetches over
HTTPS (MusicBrainz lookups, cover art, the AI through Nano-GPT, and Privacy
Mode's attestation checks), rather than its own bundle — so your machine's
trust decisions apply, and the certificates stay current with your package
manager. `SSL_CERT_FILE` / `SSL_CERT_DIR` override the search if you need
them to; the bundle it carries for [Privacy Mode](#privacy-mode)'s client is
used only on a machine that has none at all. It also carries that client,
Tinfoil's, which no distribution packages, and Tinfoil's V3 verifier beside
it.

To put it in your desktop menu:

```
mkdir -p ~/.local/share/applications ~/.local/share/icons/hicolor/scalable/apps
cp packaging/mediabrowser.svg ~/.local/share/icons/hicolor/scalable/apps/
sed "s|^Exec=.*|Exec=$PWD/dist/$(cd dist && ls DAMediaBrowser-*.AppImage)|; \
     /^#/d; \$aIcon=mediabrowser" mediabrowser.desktop \
  > ~/.local/share/applications/mediabrowser.desktop
update-desktop-database ~/.local/share/applications 2>/dev/null || true
```

### From source

The window is built with Qt (PySide6), which is a Python package, so it
lives in a virtualenv rather than being installed system-wide:

```
python3 -m venv .venv
.venv/bin/pip install -e ".[dev]"
.venv/bin/mediabrowser
```

`.venv/bin/python main.py` does the same thing. `--library <folder>` opens a
particular folder on start.

[Privacy Mode](#privacy-mode)'s end-to-end encrypted models need Tinfoil's
client, which no distribution packages, and Tinfoil's own models its V3
verifier too. Install both once, pinned by hash, into the app's own data
folder (they touch nothing else), and restart the app:

```
tools/install-private-mode.sh            # PYTHON=.venv/bin/python for the venv's
tools/install-private-mode.sh --remove   # and to take it out again
```

## Using it

**First, Settings.** The first start says so: open **File → Settings**
(`Ctrl+,`) and choose, under *Privacy*, what the app may send online —
each is off until you tick it:

- **Look up tracklists on MusicBrainz** — a search, usually the video's
  file or folder name, and the ids of the releases it finds.
- **Fetch cover art from the Cover Art Archive** — asks for the sleeve of
  the release a video was matched to. Without it, covers come from the
  video's folder, the file itself (for a Blu-ray, the artwork the disc
  carries for players' menus), or a frame of it; tick it later and the
  matched videos get their sleeves then.
- **Look up setlists on setlist.fm** — an artist's name and a date, year
  or place, usually from the video's name, with your own free API key.
- **Send videos to the AI** — chapter times, file and folder names,
  tracklists and frames, to the AI service on the *AI* tab — or, with
  **Privacy Mode** ticked under it, only to a private model whose enclave
  has proved what it is first, sealed end to end so Nano-GPT relays only
  ciphertext (see [Privacy Mode](#privacy-mode)). A line under it says, as
  you tick, where the AI's requests will go and who can read them.
- **Let the AI search the web** — the AI service searches for the show
  for the model. Never in Privacy Mode.

Everything else — scanning, playing, detecting chapters from the audio,
reading a disc's own chapters, Manual Edit — works with none of them. A
video or library marked **Private** (below) is never sent anywhere,
whatever is ticked. **Help → What Was Sent** lists everything the app has
sent since it started (see [What leaves this computer](#what-leaves-this-computer)).

**Add a folder** scans it for videos, Blu-ray disc folders and DVD folders
(a folder with a `VIDEO_TS` folder in it, as a rip copies the disc).
Everything it finds appears on the shelf; click a cover to see that video's
chapters. A disc is called after its folder; one in a folder that says only
which disc of a set it is - *Disc 1*, *CD2*, *Bonus Disc* - has the folder
above put before it: *Glass Harbor - Live - Disc 1*.

**Skipped.** What a scan finds and can't read it says, with the reason: a
disc image (`.iso` - extract it to a folder), a `BDMV` folder that isn't in
capitals, a disc still being copied or with some of its files not there, a
disc or file that couldn't be read, a folder that couldn't be opened, a link
to another folder (links aren't followed). **Show Skipped…** in the status
bar, or in the File menu, lists them all. Whatever the library knew already
of one it keeps - names, chapters, Private and all - until it can be read
again.

**DVDs** need nothing installed: the app reads a DVD's titles and chapters
straight from its IFO files, and mpv plays it. A title is one video, like a
Blu-ray's, and gets everything a video does — its frames for the AI, a
cover, songs exported. A concert DVD often has a title for each song as
well as one that plays them all; only that one is listed, since the songs
are its chapters already. A DVD copied as it is, still encrypted, can't be
read — a rip has had that removed — and its menus aren't read yet.

**Several libraries at once.** Tick libraries in the *Libraries* panel
to have them on the shelf together — searched, sorted, queued and
identified as one, each video still stored in (and locked, private or
hidden by) its own library. Double-click one, or **Open**, to see it
alone. **Rescan** rescans every library on show, and the next start shows
the same ones again.

**Libraries inside libraries.** A video's titles and chapters belong to
the video, not to the library it was named in. Add `VELVETINE` as a
library, name its concerts, then add the `MusicVids` folder around it:
MusicVids picks up every name VELVETINE has, and from then on the two
share them — name a song in either and it's named in both. It works the
other way round too: add a folder inside a library and it shows that
library's videos from there, already named. Before either, the app says
what it found and that nothing is lost. The *Libraries* panel shows a
nested library as "in MusicVids"; each keeps its own hidden folders,
playlists and Locked/Private setting, and a nested library set Locked or
Private covers its videos when they're seen through the one around it too.

**Forget** says first exactly what would go. Forgetting a library inside
another loses nothing — the one around it keeps every video, named, and
adding it again finds them all there. Forgetting one that holds videos no
other library does says how many, and how many of those had work done on
them. Either way a copy of the library as it was is kept in
`libraries/backups/`.

**Restore…** (under the *Libraries* panel, or **File → Restore Library…**)
lists those backups, newest first — kept whenever a library is forgotten,
folded into one around it, moved, or restored into — each saying what it
holds and why it was made. Restoring brings its libraries and videos back
without losing anything done since: a video that's still here keeps
whichever copy is further along, a library that's still here keeps its
settings, and the library it goes into is backed up first. A backup you
don't want can be deleted there too.

**Delete Library Data…** (right-click a library) is Forget for good: it
permanently deletes every title, chapter and name recorded for that
library's videos, its settings and playlists, the libraries inside it,
and its part of every backup — so Restore can't bring it back, and adding
the folder again starts from scratch. A library inside another shares its
videos with it, so they're deleted there too; the one around it shows
them again, untitled, on its next rescan. The warning counts what will go,
and the button only works once you tick that you understand.

**File → Delete All Library Data…** does that for every library: it permanently
deletes every library's titles, chapters, names, hidden folders,
playlists and Identify history, *every backup*, and the cached covers.
Nothing can be restored afterwards, and a folder added again starts from
scratch. The warning counts what will go, and **Delete Everything** only
works once you tick that you understand. Your video files are never
touched, and Settings (privacy, the AI and its key) are kept.

**Renamed, moved, a new NAS.** Video files renamed or moved around inside
a library are found on the next rescan — by their size and modification
time, or name and size, or for a disc its titles — and keep their titles
and chapters; the status bar says how many. If the library's own folder
was renamed or moved, the NAS has a new IP address, or the library now
lives on another NAS, right-click it and choose **Locate Moved Folder…**
(or **Locate on Network…**) and point at where it is now: it checks the
videos are there, says what will move, and moves everything with it. When
a library inside another is located and the one around it is at the new
place too — a NAS with a new address — the whole share moves together.
Simply adding the folder at its new place also finds the old catalog by
itself, once the old place is gone. Giving the NAS a fixed address, or
connecting to it by name (`smb://nas.local/…`) rather than by IP, avoids
the address ever changing.

**Network folders.** **Add Network Folder** lists the shares your file
manager is connected to or has bookmarked (or takes an address like
`smb://nas/media/Concerts`), connects if needed, and lets you pick the folder
to use. A password typed into the address isn't kept: if the share asks
for one, connect to it in your file manager and choose to remember it.
The app needs the share presented as an ordinary folder, which is
your desktop's job: **gvfs-fuse** on Cinnamon, GNOME, MATE and Xfce, or
**kio-fuse** on KDE — if neither is installed, it says which to install.
The address is kept with the library, so rescanning after the share has
dropped reconnects it first. For a big library on a NAS, a kernel mount
(`cifs` in `/etc/fstab`) is faster than either bridge; add it with plain
Add Folder.

**Scanning** shows a **Cancel** button in the status bar (also **File →
Cancel Scan**) — for the time you picked a whole drive by mistake. A
cancelled scan changes nothing.

**Tiles or list.** The shelf shows either covers (`Ctrl+1`) or a list
(`Ctrl+2`). Titles are shown in full in both — tiles grow to fit the longest
one rather than cutting it off.

**Hiding.** A big folder tree often has things you never want on the
shelf — trailers, extras, a folder of test rips. Right-click any video in it
and **Hide Folder**; for a video several folders deep you can pick which
level to hide. **Hide This Video** (or **Hide This Title** on a Blu-ray)
hides just the one — for a disc whose extras sit beside the concert, where
hiding the disc's folder would take the concert too. Hidden videos are left out of the shelf and of searches, and
the status bar counts them. Tick **Show hidden** to see them again (dimmed),
play them, or right-click to **Unhide**. Nothing is deleted or rescanned
differently — it only changes what the shelf shows. **Open Containing
Folder** on the same menu shows the video in your file manager.

**What each video is.** The list's *Type* column says what a video is
underneath, whatever chapters it has been given since: a **Blu-ray** title,
a **DVD** title, a **File with chapters** of its own, or a **File, no chapters** — which
it stays even after you add some. (A library from before this was
recorded shows plain *File* for a video whose chapters the app made, until
the next rescan reads the file once to find out.)

**Identify from the shelf.** Right-click any video and **Identify** works
out its chapters and names in the background, without opening it — the
same way Identify Library is set to (which methods, and whether the AI
may be used). The item says who it will ask — *Identify (Asks MusicBrainz
and the AI)*, or *Identify (On This Computer)*. The status bar says what it
found, and **Undo Last Identification** puts it back.

**Locked and private.** Right-click a video, or a library in the
*Libraries* panel, to set either:

- **Locked** — nothing changes it: no renaming, no chapter edits by hand,
  nothing from Identify, and a rescan keeps it exactly as stored, even
  when its file has changed or gone. It still plays and queues.
- **Private** — yours to change as you like, and the local tools work
  (detecting chapters from the audio, pasting a tracklist, Manual Edit),
  but nothing about it is ever sent to MusicBrainz or the AI.

Set on a library, either holds for every video in it, whatever a video's
own setting says. The list's *Protection* column shows which apply, with
"(library)" when it's the whole library's.

**What still needs identifying.** The list's *Identified* column, and a
dot on each cover, say how far along a video is: green when every
chapter has a real name, amber when some do, red when none do — or when
a long video has never been split into songs. Names like "Chapter 01" or
"(01)00:00:00:000", which authoring tools write when nobody named
anything, don't count. Tick **Needs identifying** to see only those;
the status bar says how many there are, and *Sort: Least named* puts
them first.

**Single songs.** A video file in one piece that runs under 11 minutes —
a music video, a festival clip — is named after its file to begin with,
without its track number or `[4K 50fps]`-style tags, so a search finds
it. That name is only provisional, and shows as **Unverified** (amber)
until it's been checked: **Mark Name as Checked** on the chapter's menu
(or renaming it) says it's right, and Identify Library checks it itself
— against MusicBrainz's recordings for free (the video's artist, a
title its file's name contains, about its length), and with the AI if
you allow it. Renaming the video renames its chapter along with it.
Longer videos in one piece are *Not split*, and are named the same way.

**Blu-ray extras.** Every title on a disc 20 seconds or longer is listed
— trailers, behind-the-scenes films and the like, not just the concert —
while a disc's second copy of the same video (the feature again without
its chapters, say) is left out. **Rename…** on any video's right-click
menu gives an extra a proper name ("Title 5" becomes "Behind the
Scenes"), kept across rescans; an empty name goes back to the scanned
one. **Hide This Title** takes away any you don't want. **Mark Named**
says a video is fine as it is — a short music video, or one named by hand
with a chapter or two left on purpose: it shows green as *Marked named*,
and Identify Library leaves it alone.

**Searching** matches video names and chapter names, without minding
capitals or accents (`cafe` finds *Café*). It switches to the list
and puts the chapters that matched underneath their video, so a song you can
only half-remember the home of is one double-click from playing — no need to
open each disc to look. `Ctrl+F` goes to the search box and `Esc` clears it;
clearing the search puts back whichever view you were using.

**Detect Chapters.** Rename a chapter at a time, or open **Detect
Chapters** to do a whole video at once.

**Just Figure It Out**, at the top, does the whole job for you: it reads
the disc's menu if there is one, looks the show up on MusicBrainz (the AI
fixing the search when the file's name finds nothing, and picking which
release is this show), measures the audio and has the AI look at the video — as many of those as
this video turns out to need, the most accurate first. It uses the AI (a
few cents), shows everything it found and where each name came from, and
changes nothing until Apply. **Report…** then tells you, step by step,
what it searched for, which releases it turned down and why, and what the
AI saw in each chapter and how sure it was.

**Hints…** beside it lets you say what you know, all optional: what the
show is known as (searched first), how many songs it has, and the setlist
in order. A release must then have those songs, and the AI is told all of
it. For a broadcast or a cut of a show - whose setlist isn't the concert's
you'd find online - the setlist is what makes the difference.

Or do it yourself. A box at the top says what this video already has, as
that decides what a tracklist does for it: **chapters that only want names**
(a disc's or file's own — a tracklist names them where they are, and nothing
moves), **chapters only estimated** from the audio (a tracklist with lengths
can place them afresh), or **one piece** with no chapters at all (they have
to be found as well as named). Nothing is proposed until you give a
tracklist or choose how; **Clear** beside the table starts again.

**Extract Blu-ray Menu** — for a Blu-ray title, this tab (the one it
opens on) is the best source there is: the disc's own
scene-selection menu, its makers' list of the songs. The app decodes
the menu from the disc itself, works out exactly which chapter each
button plays by running the disc's navigation commands in a sandbox,
draws each button highlighted as a player would, and has the AI read
the text off it — so the names are the disc's, on the chapters the
disc puts them on, with nothing matched or guessed. Chapters no
button plays (the story films between songs, an encore break, the
credits) are named by the AI's judgement and marked as such. It
needs a Nano-GPT key for the reading, costs a cent or two with
Sonnet, and takes about half a minute; **Stop** ends it at any point
and sends nothing more, as Ask AI's does. Discs whose menus are written
in Java (BD-J) can't be read this way yet, nor can a DVD's menus (its
chapters are read), and a rip to a single file has left its menus
behind — for anything but a Blu-ray the tab is switched off and says so.

**Tracklist** — three steps:

1. **Get a tracklist**, any one of four ways: look the show up on
   MusicBrainz; or on **setlist.fm**, by the artist and the date (or the
   year and the venue or city) — what was played on the night, so a
   bootleg, a broadcast or a festival set MusicBrainz doesn't have; or
   **Paste a Tracklist** from anywhere (a sleeve, a web page; durations
   optional); or go without — a video file in one
   piece then has its chapters found from the audio as soon as the dialog
   opens, and a tracklist given later takes over. The search opens
   pre-filled from the file and folder names and only runs when you press
   Search, since MusicBrainz rate-limits hard. For a box set, only the discs
   whose lengths add up to the video are ticked, so songs aren't taken from
   another night's show. setlist.fm's search opens with the artist and date
   read from the names — `20260419 Glass Harbor - Copperfield Hall.ts` is
   Glass Harbor on 19 April 2026 — and costs nothing: it needs a free API
   key of your own, from setlist.fm's API page, pasted under **Settings →
   setlist.fm**. A setlist has no lengths, so it names chapters in order
   rather than placing them; what was played from tape (an intro the band
   walks on to) is left out unless you tick it in. Choosing one also unticks
   step 3's web search, which would only have looked for the same setlist.
2. **Make the chapters from it.** It picks the best way, and says which —
   you can switch:
   - **Name the existing chapters**, when the video came with its own (a
     disc's chapters sit where its author put them). When the tracks are
     the whole video, each song is named on the chapter where its CD track
     plays; otherwise by matching durations, falling back to order (marked
     `*` — check those). The notes say which chapters start well off their
     track, and where a missing song should be split.
   - **Place chapters by the track lengths**, when the lengths cover the
     whole video: each song starts where the lengths before it add up to —
     within a second or two, as a live album's CDs are cut from the same
     master as its video. The audio then **splits each song's intro off**
     (a story video, an entrance, an intermission) as "Intro to …", with
     the song itself starting where the band does.
   - **Detect chapters from the audio**, when there are no lengths: it
     listens for the bass dropping out between songs, and checks the stage
     lighting around each quiet stretch (a quiet moment where the lights
     come *up* is a breakdown within a song). A tracklist of titles tells it
     how many songs to find and names them in order.

   The audio and lighting are only measured when needed — the audio starts
   in the background while you search — and once per session.
3. **Optionally, have the AI check** — not needed when the tracklist fits;
   worth it with no tracklist, names missing or in another script, or to
   check where chapters start (see below). It sends
   the proposal, the tracklist and a few frames of the video to a model
   that can read the song's caption off the screen, recall the setlist,
   and give the titles as the songs are known in English (see below).

Then **Apply.** Nothing changes until then, and the whole proposal is shown
first. Chapters the app made are stored in its library only, never
written into the file. Starts found from the audio are marked `~` until
you fix them.

**Asking the AI.** All of the matching above goes on times and text, and
gets things wrong: a chapter named for the song after it, a breakdown
taken for a gap, a title left in Japanese where nobody outside Japan
would search for it. A model that can *look* fixes most of that. **Ask AI**
in Detect Chapters sends it what the app knows — the file and folder
names, the chapter (or estimated) times, the tracklist if there is one,
where the audio thinks the songs stop — plus a frame or two from just
after each start, where a concert Blu-ray captions the song. It answers
with a name for every chapter, how sure it is (guesses are shown in
red), the original title where it romanised one, and, for estimated
chapters, corrected starts chosen from the measured candidates. It works
with a disc's own chapters (they stay put and get named), with chapters
placed by lengths or detected from the audio, and with no tracklist at
all. By default it also **looks the show up online** first (Nano-GPT runs
a web search for the model): on a rip whose frames show no captions,
that is the difference between guessing a plausible setlist and reading
the real one off setlist.fm — untick it for a show no site lists, or to
save a little; it's only offered when Settings → Privacy allows the AI's
web search. Settings → AI picks who searches: Kagi (the default) or
Perplexity find the right page most reliably; LinkUp is Nano-GPT's own
and the only one allowed on an account with Zero Data Retention switched
on, so the app falls back to it, and says so, when the other is refused.

Some models take only so many pictures in a request. When one says so, a long
disc menu is read in several requests, and Detect Chapters' frames go several
to a picture; the app remembers it until it is closed. A model that refuses
one of the settings a request is sent with is asked once more without them,
and if Nano-GPT no longer lists the model, the error says that. Anything asked
again goes by Settings as they are by then: with the AI switched off meanwhile,
or Privacy Mode on, it doesn't go.

**List Models** in Settings → AI shows only models that can look at
pictures, which everything here needs, with `anthropic/claude-sonnet-5`
(the default, and the one this app was tested with) and
`anthropic/claude-opus-5.5` first. Any other OpenAI-compatible service
and vision model can be used — set the endpoint (https, unless it runs
on this computer, its local network or an onion service: the key is never
sent in the clear, nor handed on by a redirect to another site) and model
— but web search is Nano-GPT's own and is switched off elsewhere, and
another model may not read menus and video frames as well.

**Providers.** The AI tab's **Provider** list fills in the one endpoint:
NanoGPT, Chutes, Tinfoil, Anthropic, or Other (any OpenAI-compatible
service). Choosing one fills in its address and a model that can see; the
key field says whose key it is, and each provider keeps its own key in the
keyring, so switching to another and back loses none. The protocol is not
a setting: it follows from the address, however the address got there —
chosen, typed by hand, or an older `settings.json` — and so do the sealing,
where the key may go and the privacy marks. Under **Speaks** the form says
which:

- **Tinfoil** (`https://inference.tinfoil.sh/v1`, preliminary): every
  model end-to-end encrypted — highest privacy, Privacy Mode or not. Before
  anything is sent, Tinfoil's router enclave is attested with Tinfoil's V3
  format: its attestation document, asked of `inference.tinfoil.sh` itself
  for a fresh nonce, is checked on this computer by Tinfoil's V3 verifier,
  and carries everything it is checked against, so nothing else is
  contacted. Each request is then sealed here to its key — post-quantum,
  with ML-KEM-768 and X25519, which the marks say — and sent over a
  connection pinned to the TLS key the document binds; Tinfoil sees only
  ciphertext. It needs Tinfoil's client and its V3 verifier (the AppImage
  carries both; from source, `tools/install-private-mode.sh`). That the
  router hands a request only to attested model enclaves is its published
  code, not something this app checks.
- **Chutes** (`https://llm.chutes.ai/v1`, or its Anthropic-style proxy
  `https://claude.chutes.ai`): a model whose id ends `-TEE` is sent only
  end-to-end encrypted to one attested Chutes instance — partial privacy,
  preliminary — and its other models in the clear, which Chutes reads. The
  Chutes key goes to Chutes' three own addresses alone (llm, claude and
  api.chutes.ai). See [Privacy Mode](#privacy-mode) for what the encryption
  rests on.
- **Anthropic** (`https://api.anthropic.com`): Claude through Anthropic's
  own Messages API, spoken natively, the key sent as Anthropic takes it.
  Not private.

The model's note says how private it is there — *🔐 End-to-end encrypted
(Tinfoil) · Highest privacy*, *Partial privacy*, *Not private* — and so does
the status bar. A model the provider's own list says can't look at pictures
is never sent frames: the request is refused, in words, before anything
goes. Web search stays Nano-GPT's own.

**Romanised titles.** The name a Japanese song goes by outside Japan is
rarely a translation of it: きらくも! is released as "Kirakumo!", not
"Glitter Cloud", and カゲナミ as "Kagenami". So wherever the AI names songs (the
*Romanised titles* box, on by default) it gives each title as the song is
officially released in English-language markets — a romanisation, or the
song's official English title where it has one — and never translates the
meaning. **Romanise Titles with AI** in the Chapters menu does just that
for names already there: it lists them and says where they'd go, and sends
them when **Romanise** is pressed. A romanised chapter keeps its original title
underneath, so a search in either script finds the song (the dot beside
it is purple).

It runs through [Nano-GPT](https://nano-gpt.com), a pay-as-you-go
gateway to Claude and other models: make an account, add a few dollars,
tick *Send videos to the AI* under **File → Settings → Privacy**, then
paste an API key on the *AI* tab and pick a model
(`anthropic/claude-sonnet-5` is the default and reads captions fine;
Opus is more careful and several times the price). A concert's chapters
cost a few cents. The key is kept in the system keyring (GNOME Keyring,
KWallet), never in a file; without one, set `NANOGPT_API_KEY` in the
environment instead (it goes to Nano-GPT's own server alone). A locked
keyring is asked for its password only when you need the key: **Unlock…**
in Settings → AI, or a button that sends to the AI (Ask AI, Read the Menu,
Just Figure It Out, Romanise, Identify's Start). Opening a window never
asks, and with the AI switched off the key isn't read at all. The key goes
only to the server it was entered for: change the endpoint and Settings asks
once, remembering a No (**Ask again…** asks once more); and before it goes
over plain http to another machine on your network, Settings asks too.
Nothing is sent until you press Ask AI, and nothing
is applied until Apply. Ask AI says, before you press it, what it will
send and where to: through Nano-GPT to the model's maker, who can both
read it — or in Privacy Mode, sealed to an attested enclave. **Stop**
sends nothing more: a request still waiting on Privacy Mode's attestation
isn't sent at all, and an answer that comes after Stop isn't used, not
even to ask again.

**Manual Edit** (`Ctrl+Shift+K`, or the button under the chapter list)
is for doing it all by hand — no AI account needed, and the way to name
a video nothing else can. The video plays right in the main window, with
a timeline of its chapters beneath it and the chapters beside it. It has
the window to itself while it's open: the queue is put away, and the
libraries, the toolbar and the menus that play something else or change
the library are switched off, until you save or cancel.

- Get close, then exact: jump ten seconds, five or one (buttons, or
  ←/→ with Ctrl or Shift for the bigger steps), then a frame at a time
  (`,` and `.`). Page Up/Down go to the previous or next chapter; click
  the timeline to go anywhere.
- The timeline zooms — the mouse wheel over it, the buttons under it, or
  `+` and `-` (`0` for the whole video again) — down to half a minute
  across, where a chapter can be dragged to the tenth of a second. A
  whole concert in its width is several seconds to the pixel. Zoomed in,
  it follows the playhead, and Shift and the wheel move along it.
- **Show Audio Levels**, under the timeline, draws how loud the video
  is along the way, the bass brighter over the rest: where the bass
  drops away is usually where one song ends and the next hasn't
  started. It's only measured when you ask, since it reads the whole
  file's audio once — a few seconds to a minute, longer from a network
  share. It can be stopped, the video can be worked on meanwhile, and
  what's measured is kept until the app closes. Files only, not discs.
- **Insert chapter here** (or `M`) starts a chapter at the playhead and
  puts you straight into its name; Enter goes back to moving through
  the video.
- Know the setlist? Paste it into *Names in order* first, and each
  chapter you insert takes the next name — or name the chapters in
  order afterwards.
- Click a chapter to go to where it starts; double-click to play it
  from there. Its name is typed in the box under the list (`Enter`).
  The selection keeps up with the chapter that's playing, unless you're
  typing a name.
- A chapter a little out is dragged along the timeline, started at the
  playhead, or nudged a second; `Delete` removes one. **End chapter
  here** (or `E`) is for a song that has finished before its chapter
  has: the next chapter starts at the playhead instead. **Hear the
  Join** (or `J`) plays from five seconds before the selected chapter
  starts, to check it by ear.
- The chapters always share the whole video between them — each ends
  where the next starts, the last where the video does — so moving a
  boundary takes from one chapter what it gives the other, a boundary
  never goes past the one either side of it, and the lengths in the
  list add up to the video's. Times are shown to the tenth of a second,
  the playhead's and the chapters' alike.
- **Undo** (`Ctrl+Z`) takes back each change in turn — a chapter put in,
  taken out, moved or named — and **Redo** (`Ctrl+Shift+Z`) makes it
  again.

Nothing changes until **Save Chapters**, and leaving with changes
unsaved — closing the window included — asks first. A chapter whose
start and name you left alone keeps where its name came from, and if you
only renamed chapters, a disc's or file's own chapters stay its own. The
video is drawn into the window on X11 — on a Wayland desktop the app
runs under XWayland for this (and so does mpv), unless
`QT_QPA_PLATFORM` is set to `wayland` alone, in which case it plays in
mpv's own window, the editor still drives it, and it says how to bring
it in.

**Identify Library** (`Ctrl+I`, in the File menu) does all of that for
every video that still needs it, unattended — start it and walk away. You
choose which methods it may use:

| | |
|---|---|
| MusicBrainz tracklists | free; only used when a release's tracks add up to the video |
| setlist.fm setlists | free, with your setlist.fm key; only when the video's name gives the artist and the date. Names the chapters in order when there's one per song, tells the audio how many songs to find, and gives the AI the setlist so it needn't search the web |
| Split videos in one piece where the music stops | free; the chapters still need names |
| Read Blu-ray menus | AI; the disc's own names, a cent or two a disc |
| AI looks at the video and searches the web | AI; a few cents a video. It also corrects a MusicBrainz search the file's name got wrong, and picks which release is the show |
| Romanise titles | AI; as known in English (Kirakumo!, not "Glitter Cloud"); a fraction of a cent |

and whether the AI is **only a last resort** (free methods first, AI for
what they couldn't name) or **most accurate first** (a Blu-ray's menu
before MusicBrainz), how many AI requests the run may make at most, and
whether to **leave out names the AI marks as guesses**. Every request sent
counts, each part of a long menu and one asked again included; a menu that
needs more than are left isn't begun. It shows what the run could cost before
it starts; with no AI methods ticked, nothing.

It holds itself to a stricter standard than any method does with you
watching: it only fills in what's missing — a chapter that already has a
real name keeps it, and chapters are only placed afresh for a video in
one piece, or one whose estimated chapters nobody has named. Each video
is saved as it's done, so the shelf fills in while it runs and stopping
keeps what's finished; the rest of the app stays usable meanwhile (a
rescan waits until it's done). **Undo Last Identification** puts back
every video the last run changed.

**Edit Tracklist** fixes names that came out shifted — shift them up or down
rather than retyping; a name pushed off the end waits in "unused". Or drag a
name to the chapter it belongs on: the chapters stay where they are and only
the names move. Dropped on an unnamed chapter it fills it; dropped on a named
one, or between two, the names in between close up. Names can be dragged out
to "unused" and back in.

The dot beside each chapter says where its name came from: green for one you
typed, teal from the disc's own menu, blue from MusicBrainz, orange from
setlist.fm, purple from the AI, grey embedded in the file, and dim for one that is still just a number. A rescan keeps the names you
gave and re-reads the embedded ones.

To fix a boundary, play the video, pause where the song really starts, and
**Split at Playhead** (`Ctrl+K`). **Merge with Next** (`Ctrl+M`) undoes a
split that shouldn't be there, and **−1s / +1s** (`Ctrl+[` `Ctrl+]`)
nudges one. **Reset to the File's Chapters** (in the Chapters menu, or a
chapter's right-click menu) goes back to the file's own. Chapters made or
edited here survive a rescan, as long as the video's length hasn't changed.

**Starting over.** **Reset to Defaults…** on a video's right-click menu
puts it back as it was first scanned: the names given here, chapters made
or edited here, the name you gave it, its MusicBrainz release and its
hidden flag are cleared, and its chapters are read from the file or disc
again (names the file itself carries come back). The same on a library's
right-click menu in the *Libraries* panel, or **File → Reset Library to
Defaults…**, does that for every video in it and forgets its hidden
folders and last Identify run — and, only if you tick the box, its
playlists. Each asks first, saying what goes and what stays: locked
videos stay whole, every video keeps its locked or private setting, and
one whose file can't be read at the moment is left as it was. **File →
Undo Reset** puts the last reset back, even after a restart.

**Playing.** Playing a chapter queues the rest of its video behind it, and
each one rolls into the next. Right-click a cover to add a whole video to the
queue, or pick single chapters with **Add to Queue** — Ctrl- or Shift-click
to pick several at once, and chapters found by a search can be queued from
the list directly. A double-click on a chapter plays it as audio; Playback →
**Play by Default → Video** makes it video instead, and with it the detail
page's main Play button and what Add to Queue starts an empty queue as.

One mpv plays the whole queue, and is always handed the next piece before
the one playing ends, so it opens the next file early and goes straight on:
chapters of one video that follow each other play as one, with no join at
all, and a queue that jumps between videos and discs moves from one to the
next as seamlessly as mpv can. The seek bar, transport and queue drive it
over mpv's IPC socket. Click anywhere on the seek bar to jump there, or
drag it. Playing video, the seek bar marks where each chapter starts;
hovering a mark names the chapter.

**Video in the app.** Video plays in the main area (Playback → *Play Video
in the App*, on by default), with the transport bar below it. **Fullscreen**
(`F11`, or `F` with the video focused) fills the screen with the picture
alone; the transport bar comes back while the mouse moves, and `Esc`
leaves. **Back** leaves the video playing out of sight, and **Show Video**
on the transport bar brings it back — so does clicking the cover or title
of what's playing, or Playback → **Show Video** (`Ctrl+Shift+V`).
Double-clicking the playing row in the queue starts it again. With the
video focused, some of mpv's own keys work too: `S` saves a screenshot
(to *Pictures/DA Media Browser*), `V` shows or hides subtitles, `J` steps
to the next subtitles and `#` to the next audio track.

**Pop Out** on the transport bar (Playback → *Pop Out to mpv's Window*,
`Ctrl+Shift+P`) carries the video playing in the app on in mpv's own window
from the same moment — paused or not, with the same volume, subtitles and
tracks — where all of mpv's own controls work, and the transport bar still
drives it. **Into App** brings it back the same way. It takes a new mpv, so
there's a moment's gap (a few seconds for a Blu-ray, which has to be opened
again). The rest of the queue plays where the video went until video is
next chosen to play. To play one video in mpv's own window
instead, choose **Play Video in mpv's Own Window** — on every right-click
menu, and on the arrow beside the detail page's **Play Video** — or untick
the setting to make that the default (the menus then offer *Play Video in
the App*). mpv's own window stays open from one video to the next. (On a desktop where the app runs on Wayland itself rather than
XWayland, video always plays in mpv's own window.) On a computer with no GPU
acceleration — a virtual machine, a remote desktop — mpv draws the video, in
the app or in its own window, with the processor (a software renderer),
which takes more of it.

**The queue.** The whole queue plays as audio or as video: what starts it
says which, and whatever is added after plays the same way. The
**Audio / Video** button above it switches all of it — what's playing too,
carrying on from the same moment (video where it plays by default).
Double-clicking a row plays it. Ctrl- or Shift-click several rows to
**Remove** them at once (or press `Delete`), and drag rows — one or
several — to reorder. Choosing something to play while paused plays it. Whatever
you do to the queue while it plays, what's playing carries on and what
comes next follows the change.

**Playlists.** **Playlists → Save Queue as Playlist…** in the queue panel
(or the Playback menu) saves the queue under a name — chapters from as
many videos and discs as you like, and whether it was playing as audio or
video. Each saved playlist can then be played that way, or as audio, or as
video here or in mpv's own window, or added to the end of the queue
(playing as the queue does); and renamed or deleted. Playlists are kept with the library, so
they go with its catalog to another device, and an entry whose video's
chapters have since been split or merged still finds its song by where it
starts.

**Chapters for other tools.** The app never writes to a video, so the
chapters it finds live in its own library. To have them inside your
files, right-click a video (or use the Chapters menu) and **Export
Chapters…**, and pick the kind of file by what you'll use:

- **Matroska chapters for mkvmerge** (`.xml`) —
  `mkvpropedit concert.mkv --chapters chapters.xml` puts them into an MKV
  in place, or `mkvmerge -o out.mkv --chapters chapters.xml concert.mkv`
  into a copy.
- **FFmpeg metadata** (`.txt`) —
  `ffmpeg -i concert.mp4 -i chapters.txt -map 0 -map_chapters 1 -c copy out.mp4`.
- **CUE sheet** (`.cue`) — for audio players and splitters.

An unnamed chapter goes out as its number. A disc title's chapters count
from the title's start, which is where a rip of it starts too.

**Songs for your phone.** **Export as Audio…** on a chapter's right-click
menu (Ctrl- or Shift-click several first), or **Export Songs as Audio…**
on a video's, saves songs as audio files in a folder you choose: **FLAC**
to keep them lossless, or **Opus** to keep them small (160 kbit/s unless
you pick otherwise). Each is cut exactly where its chapter starts and
ends, named `03 Northbound.opus`, and tagged with its title, the video's
name as the album, its track number and the artist you give, with the
video's cover inside. Surround sound is mixed down to stereo, and a video
with a stereo track as well (a DVD's LPCM, say) gives that one. By default
each video's songs go in a folder named after it. Songs already there are
asked about: replaced, or kept and skipped.

| | |
|---|---|
| `Space` | play / pause, while something plays - wherever you aren't typing (`Ctrl+Space` too) |
| `Ctrl+←` `Ctrl+→` | back / forward 10s |
| `Ctrl+Shift+←` `Ctrl+Shift+→` | previous / next chapter |
| `Ctrl+.` | stop |
| `F11` | fullscreen video (in it: Space, ←/→ 10s, `F`, `Esc`) |
| `S` `V` `J` `#` | with the video in the app focused: screenshot, subtitles on/off, next subtitles, next audio track |
| `Ctrl+Shift+P` | pop video out to mpv's window, or bring it back |
| `Ctrl+K` | split the chapter at the playhead |
| `Ctrl+Shift+K` | Manual Edit (in it: Space, ←/→, `,` `.`, `M`, `E`, `J`, Page Up/Down, `+` `-` `0`, `Ctrl+Z`) |
| `Ctrl+M` | merge the selected chapter with the next |
| `Ctrl+[` `Ctrl+]` | move the selected chapter's start 1s earlier / later |
| `Ctrl+1` `Ctrl+2` | tiles / list |
| `Ctrl+F` | search |
| `Ctrl+R` | rescan |
| `Esc` | leave fullscreen, or back to the shelf |

Media keys work too, where the keyboard has them.

## Privacy Mode

Ordinarily the AI's requests go over https to Nano-GPT, which passes them
on to whoever runs the model: both can read the file and folder names, the
chapter times, the tracklist and the frames. **Privacy Mode** (Settings →
Privacy, under *Send videos to the AI*) sends them only to a private model
running in a trusted execution environment, and only once that enclave has
proved what it is. The checks are DA Assistant's, line for line.
[Security and privacy](docs/security-and-privacy.md) explains in detail
what each kind of model proves, what each mark means, and what is someone's
word.

Privacy comes at three levels, the same in every DA app:

- **Highest**: end-to-end encrypted to an attested enclave whose software
  is measured — nano-gpt's `private/` models, and every model on Tinfoil.
- **Partial**: attested, but with a gap in what is proved — nano-gpt's
  `TEE/` models, whose text passes nano-gpt's gateway in the clear, and
  Chutes' `-TEE` models, encrypted all the way to a key that rests on
  software Chutes signs.
- **Not private**: every other model, whose provider can read your text.

Privacy Mode's private model can be a `private/` or `TEE/` model on
Nano-GPT, any model on Tinfoil, or a `-TEE` model on Chutes — that one
only with **Strict** off, since Chutes' is always partial. A window that
has asked the AI goes on only at its level or higher: change Settings from
Detect Chapters to a less private model once it has an answer — from a
`private/` model to an ordinary one, or to Chutes — and nothing more is
sent from it, in words that say both levels; close it and open it again to
use the other model.

On Nano-GPT there are two kinds, and the private model's name says which:

- **`private/` models are end-to-end encrypted** (nano-gpt's Private
  Mode). Before anything is sent, the enclave — Tinfoil's router — is
  attested: its hardware report, signed by AMD (SEV-SNP) or Intel (TDX),
  and its software release, against Tinfoil's record of it on Sigstore. The
  request is then sealed on this computer to a key only that enclave holds
  (X25519: nano-gpt's relay still serves Tinfoil's older attestation, so
  these aren't post-quantum yet), and the reply comes back sealed the same
  way. Nano-GPT relays only
  ciphertext: it sees your account, the model, when, how much and the
  cost, never the frames or the names. The enclave is attested again once
  its proof is five minutes old, time asleep included. The default,
  `private/kimi-k3-1-pro` (Kimi K3.1 Pro, post-trained from Kimi K3), can
  see the frames and always reasons, which makes it one of the dearest;
  `private/deepseek-v4-1-flash-1214` is quicker and far cheaper. They cost
  about 5% more than the same model as `TEE/`. They haven't been tried
  against this app's prompts as thoroughly as Claude Sonnet has.
- **`TEE/` models are attested, not sealed.** Before the first request,
  and again once that is 15 minutes old, the app asks for a fresh Intel TDX
  quote binding the model's signing key to a nonce of its own, and checks
  it up to Intel's root (revocation and Intel's TCB information included),
  with the GPU evidence sent to NVIDIA's attestation service and its signed
  verdict checked in turn; and beside it, for a nonce of its own, RedPill's
  gateway's own report, whose quote binds every key the gateway signs
  replies and their receipts with. But Nano-GPT's gateway reads what is
  sent on the way. And what is attested is said, first of all:
  - **RedPill's gateway**, for every `TEE/` model RedPill serves: it reads
    **TEE gateway attested**, in amber.
    The gateway passes each request on to the machine that runs the model,
    which the app doesn't attest: that it's a verified TEE is the gateway's
    word, in each reply's signed receipt. The GPUs NVIDIA vouched for aren't
    tied to the gateway's quote, so they may be another machine's (*GPUs not
    tied to the quote*). A model whose own evidence comes relayed for a
    nonce that isn't the app's, or times out, is attested through the
    gateway alone, short of GPU evidence too.
  - **Chutes' instances**, for the models Chutes serves (`TEE/kimi-k3`):
    every instance that could answer, each with its own GPUs. They sign no
    replies. Those Chutes serves first are answered by RedPill's gateway now
    and then, which is attested and named as well.
  - The Tinfoil-hosted ones offer no attestation here, and are refused.

  Each request is streamed, and its reply checked against the record
  nano-gpt keeps of it, found by the receipt the reply names: signed by one
  of the attested keys, for the exact bytes that came, with RedPill's
  receipt for it holding — for this reply, served after
  its request was sent (this computer's clock, give or take five minutes),
  so an earlier reply handed back fails. Only then does the reply read
  **✓ TEE, verified**. Nano-GPT takes the price RedPill charged out of its
  models' replies after they are signed; the app works that price out, asking
  nobody, and puts it back before comparing, so one changed in any other way
  never reads as verified.
  Signed, but from a model whose every reply nano-gpt rewrites, so that its
  text can't be compared, it reads **TEE, signed, text not compared**;
  with no record to read (Chutes keeps none), or a text that couldn't be
  compared with it (cut short, or a price not found in time), **⚠ TEE, not
  verified** — as does a reply whose record comes without a receipt, which is
  what says when it was served; signed by another key, for other bytes or with a receipt
  that doesn't hold, **⚠ TEE, check failed**. Each mark's tooltip says what
  it means and what is someone's word. On Help → What Was Sent, the request
  itself reads *received by the attested TEE* only once its reply's record
  shows it, else *⚠ not shown to reach the attested enclave*. The record
  hashes the request as nano-gpt passed it on, so that it was what the app
  sent rests on nano-gpt.

  **Name the provider behind each TEE reply** (under Strict, off by
  default) shows who RedPill's gateway passed a reply on to — *✓ TEE,
  verified · run by Phala* — from RedPill's public record of the session
  its receipt names. That one request goes to `api.redpill.ai` directly, not
  through Nano-GPT, so RedPill sees this computer's internet address and
  that one of its models was used around then; it carries only the
  session's id, never what was sent or the key, at most 1 MB once a session
  (about an hour), and never for a model Chutes serves. What it names is
  RedPill's word, believed only as the signed receipt names it. Like the
  rest of Privacy Mode it only ever tightens a run: it counts for one only
  if it was on when the run began and still is — switched off, nothing more
  is looked up, at once; switched on, it applies from the next run.

Nothing is sent if an enclave can't be attested, and nothing ever falls
back to the ordinary model. There is no web search: Nano-GPT would have to
read the request to run one. **Strict** refuses an enclave that proved less
than it could — an older release, Intel's or NVIDIA's services out of
reach, RedPill's gateway, GPUs not tied to the quote — rather than using it
in amber. Which models that leaves depends on how nano-gpt serves them at
the time: often only the `private/` ones and the `TEE/` ones Chutes alone
serves. After a `TEE/` reply its
attested keys were to sign that reads less than verified, it attests the
model again before anything more is sent to it, as every run does after a
reply whose check failed. **Check Attestation**
attests the enclave on the spot, sending nothing for it to read, for free,
and says what was attested; **Test** on the AI tab asks the private model
one word, through the same checks. The private model's list is nano-gpt's,
public: no key is sent to read it.

An operation's privacy is fixed when it starts — a Detect Chapters window
opened, an Identify Library run — and only ever tightens: switch Privacy
Mode on, or the AI off, and a run already going sends nothing more to the
ordinary model. While Privacy Mode is on the status bar says so ("AI,
sealed end to end, highest privacy", or "AI, TEE attested first, partial
privacy"), and after an answer,
Detect Chapters says what was attested and what the reply's check found;
so does Test.

**Chutes' `-TEE` models** (preliminary) are sealed on this computer with
this app's own client, not Chutes' (which checks nothing), using ML-KEM-768
from the `cryptography` package already pinned, so nothing new is
installed; where that has no ML-KEM, they are refused in words. For each
request it asks Chutes for the model's instances, each with its key and
single-use nonces, and attests every one not attested in the last 15
minutes: its Intel TDX quote up to Intel's root, for a nonce of its own,
binding that key; its GPUs' evidence through NVIDIA; and its VM image
against the measurements Chutes publishes. An instance that falls short,
or whose GPUs NVIDIA didn't vouch for, is left out and never sealed to. The
reply streams, each piece held to its number: one dropped, repeated or out
of place, or a stream cut short, is refused. It is always partial: the
program inside each instance that makes and holds the key, Chutes' aegis
library (`chutes-aegis.so`), is a closed binary admitted by Chutes'
signature, not measured, and the list of measured images is Chutes' own.
Chutes sees your account, the model, timing, sizes and cost; the
instance's operator, a third-party miner, only ciphertext.

The end-to-end encrypted models need Tinfoil's own client, which the
AppImage carries and `tools/install-private-mode.sh` installs from source;
it is pinned by hash (`packaging/private-mode.lock`), and so is Tinfoil's V3
verifier beside it (`packaging/tinfoil-v3.lock`), which Tinfoil's own API is
attested with. Nano-GPT's own client
is a Node package run with `npx …@latest`, which would let the party the
encryption keeps out update the code that holds what you send: it isn't
used. Checking a `TEE/` model's attestation needs Python's `cryptography`
package; without it, nothing is sent to one.

## What leaves this computer

Only what is ticked in Settings → Privacy, and never anything about a
video or library marked Private. The app contains no telemetry, analytics
or crash reporting of its own and has never sent any; it keeps the
reporting built into the libraries it uses off, and `--check-telemetry` reports what it can see in a
running copy (it can't prove that nothing else on the computer reports). [Security and privacy](docs/security-and-privacy.md)
goes through every service the app contacts, when and with what, the
network rules, where keys and passwords are kept, and what the app can't
protect you from.

| To | What | When |
|---|---|---|
| MusicBrainz | a search, usually the video's file or folder name; a release's id | a tracklist is looked up |
| Cover Art Archive (and the Internet Archive, where it keeps the pictures) | a release's id | a matched video gets its sleeve |
| setlist.fm, with your key | an artist and a date, year or place | a setlist is looked up |
| Nano-GPT, or the endpoint on the AI tab | file and folder names, chapter times, tracklists, frames | the AI is asked; in Privacy Mode sealed to an attested enclave |
| Nano-GPT; Intel; NVIDIA; Sigstore; Tinfoil's proxies for AMD's certificates and its GitHub releases | a fresh nonce and the enclave's own evidence: nothing about your videos | Privacy Mode attests an enclave |
| Tinfoil (`inference.tinfoil.sh`), with Tinfoil chosen | a fresh nonce for its V3 attestation document, no key; nothing else is asked for it | before a request, once the last attestation is five minutes old or past its deadline |
| RedPill (`api.redpill.ai`), directly | a `TEE/` reply's session id: nothing about your videos, no key | only with *Name the provider behind each TEE reply* on, after a reply whose receipt holds |

Everything goes over https. Plain http is accepted only for this computer,
its local network and Tor onion services — an endpoint of your own, say —
and anything else is refused before a byte is sent, never quietly
rewritten to https; certificates are always checked. Nothing that carries
a key or what you send follows a redirect — the AI's requests, Privacy
Mode's checks, setlist.fm's, MusicBrainz's: it is an error saying where the
server pointed, and nothing is sent there (if the AI endpoint has moved,
put its new address in Settings → AI). Anything else follows one only to
where the request could have gone in the first place: never from https to
plain http, and never from a server out there onto your own network. A
server on your own network is reached directly, whatever the environment's
proxy says;
everything else goes through it, `ALL_PROXY` included, and a proxy the app
can't go through (SOCKS: use Tor's `HTTPTunnelPort` instead) means nothing
is sent rather than sent around it. Plain http to an onion service goes
only through a proxy on this computer. An API key with a space or a hidden
character in it, picked up where it was copied from, is refused in words
that don't repeat it. So is an address with a user name or password
written into it (`https://alice:secret@host/v1`): the app sends neither,
Settings won't save one — the key goes in its own field — and
`settings.json` is written without the password.

**You can always see where things can go.** The status bar's right-hand
corner says it — "Online: MusicBrainz · Covers · AI", "AI, sealed end to
end" in Privacy Mode, or "Nothing goes online" — and hovering it lists each
place, with why one is off (switched off, no key yet, no web search in
Privacy Mode). Each time something is sent it says where for a few
seconds ("Sent to coverartarchive.org"): covers are fetched in the
background, by themselves, and this is where that shows. A click opens
What Was Sent.

**Nothing is sent until a button that says where is pressed.** Every
control that sends something says what and to whom before it's used:

- Detect Chapters: Search MusicBrainz and Search setlist.fm say what goes
  in their notes; Read the Menu, Ask AI and Just Figure It Out say where
  the AI's requests go and who can read them, and Just Figure It Out names
  only the services it will really ask — one switched off is said to be
  off. Making the chapters from a tracklist (step 2), pasting one and
  measuring the audio happen on this computer, and say so.
- Identify Library: each method says where it sends, or that it runs on
  this computer; one that's off says why under its box; and the estimate
  names every place the run will send to, the covers that follow included.
- A video's right-click Identify says who it asks — *Identify (Asks
  MusicBrainz and the AI)*, or *Identify (On This Computer)*.
- Romanise Titles lists the titles and where they'd go, and sends them only
  when Romanise is pressed.
- Settings' List Models, Test and Check Attestation say where they go, the
  web search note names the engine, and the Nano-GPT key's going with List
  Models is said.

Links (setlist.fm's credit, About's) say on hover what they open, and open
in your web browser — that's the browser's request, not the app's, so it
isn't on What Was Sent. A link that isn't https isn't opened at all.

**Help → What Was Sent** lists every request since the app started, as it
is made: to whom, what it carried, how it travelled (in the clear over
https, to a TEE model attested first, or sealed end to end), whether it went, and
which window or run it was for — and for the AI, the words it was sent,
the frames left out. A request is listed the moment it goes, as waiting
for its answer, and its row is brought up to date when the answer, a
failure or Stop comes: one stopped says so, and whether it had gone.
Above the list it says where things can go from now on. The list is kept in memory only, and is gone when the app closes; the
app turns core dumps off as it starts, so a crash doesn't write it to disk.

## Another device

A catalog — a library's chapters and names — can go with you. The same
NAS is usually mounted somewhere different on each machine
(`/run/user/1000/gvfs/smb-share:…/Concerts` on one, `/mnt/nas/Concerts`
on the next), so the app doesn't go by that: a catalog belongs to a
folder when most of its videos are in it, at the same place relative to
it.

- **Copy the data folder across** (below) and add the folder on the new
  machine: if it has no catalog there yet, the app finds the copied one
  whose videos are in it, moves it onto the new path — names, hidden
  videos, covers and all — and then scans.
- Or **File → Export Catalog…** on one device and **Import Catalog…** on
  the other, pointing it at the folder there. If that device has already
  scanned the folder, the two are merged: each video keeps whichever copy
  is further along, and names given by hand come across either way.

## Where things are kept

Under `$XDG_DATA_HOME/da-media-browser` (`~/.local/share/...` by
default):

```
libraries/<hash>.json   one file per outermost library folder: chapters and their
                        names, with the libraries nested inside it
libraries/backups/      a copy of a library file before it's merged, moved, restored
                        into or forgotten (File → Restore Library…)
artwork/<id>.jpg        cached cover art
settings.json           app preferences
```

The Nano-GPT and setlist.fm keys are in the system keyring, under
`da-media-browser`; beside the Nano-GPT key, the server it was entered
for, the only one it goes to (Settings asks before it goes to another). Run from source, Privacy Mode's client is installed
into `private-mode/` there. The data folder and the folders in it are
readable only by you (their permissions are set to `0700`, also when they
are there already), and the app's own files in them only by you (`0600`):
they name every video in every library. Each file is written whole or not
at all — to a file of its own beside it, flushed to the disk, then put in
its place — so a crash or a power cut never leaves one half written; so are
the chapters, catalogs and songs you export.

A library file or `settings.json` that can't be read is never written over.
A damaged one is set aside beside where it was, as `<name>.unreadable`
(then `.unreadable-2` and on), and the app says which library it was and
where the file is kept; the library starts afresh when it's added again,
or comes back from a backup with **File → Restore Library…**. One the disk
couldn't give just now is left alone, and nothing is saved over it until it
can be read.

Choosing a folder or a file in the app's file dialogs leaves your desktop's
list of recent files (`~/.local/share/recently-used.xbel`) as it was, where
the dialog is GTK's (GNOME, Cinnamon) and would add to it, and the folders
they visit stay out of `~/.config/QtProject.conf`, which every Qt program
shares: they are remembered only until the app closes. Run under firejail,
the app uses Qt's own file dialogs: the desktop's would stop it at the first.

Nothing is ever written into a library. Every file the app writes,
renames or deletes — library records, backups, covers, settings — is
checked first to be inside its own data folder, and anything else is
refused, so even a bug can't reach a video. Forgetting, restoring,
moving or deleting a library's data only ever changes those records. The app opens media files only to
read them (ffprobe, ffmpeg, libbluray and mpv all only read), never renames,
moves or deletes one, and puts no file of its own beside them: a library on
a read-only share works exactly like any other. **Export Catalog**,
**Export Chapters** and **Export Songs as Audio** refuse to save into a
library folder, and screenshots — `S` in the app or in
mpv's own window — go to *Pictures/DA Media Browser*. `tests/test_read_only.py`
holds this in place: it lists every place in the code that can write a
file, and runs a scan, cover and frame grabs, audio analysis and the
exports over a write-protected library, checking every byte and timestamp
after; `tests/test_dvd.py` does the same with a write-protected DVD.

A rescan only re-reads files whose size or modification time changed, so
rescanning a large library is quick.

A rescan never forgets a video just because its file isn't there right now.
If the library folder itself is unavailable — a network share that has
dropped, a drive that's unplugged — the rescan stops and changes nothing.
Individual files that are away are kept, names and all, and listed as
missing; putting them back and rescanning restores them, and one renamed
or moved within the library is found under its new name. A file that
couldn't be read this time keeps what was known about it too, as does
everything in a folder that couldn't be opened. To see which
videos are missing, and which folder each was in, press **Show Missing…**
beside the count in the status bar, or use **File → Show Missing Videos**;
a folder that isn't there at all is marked as such, and **Copy List** puts
the whole list on the clipboard. To let go of
videos that are gone for good, right-click one and **Remove from Library**,
or use **File → Remove Missing Videos**.

A library whose folder doesn't answer is shown as **Not connected**, in the
library list, the status bar and on its videos, rather than as lost. Which
files are there is found out in the background, each library's own folder
first. A share that goes 10 seconds without answering is taken as gone: the
look at it is ended, and the window opens and searches without waiting on
it. A library not connected is
asked again every 30 seconds — a look at its own folder alone — and comes
back by itself when it answers. Its videos can't be played while it's away,
aren't offered by Remove Missing Videos, and have no cover looked for.

Nothing in the app waits on something that doesn't answer. A keyring that
is locked with nobody to give its password is given 2 seconds, then the app
goes on as if no key were kept. Rescan leaves out a library that isn't
connected; a scan, Locate Moved Folder or Import Catalog that is cancelled
but stuck on a share that has gone is let go of after 3 seconds, and saves
nothing. Stop in Export Audio, Detect Chapters (asking the AI, or reading
the disc's menu) and Identify Library works the same way. Without a Stop, a scan, Identify's look at the
audio, Detect Chapters' measuring and an export end by themselves when the
share they read from stops answering: once one has stood still for 10
seconds, the share is asked, and if it doesn't answer it is taken as gone
and said so (a long film being read, however slowly, is never cut short).
A rescan that fails that way looks at the library again, so it shows as
not connected and the next rescan leaves it out. Quitting ends the app,
and any program it started, even with work still under way. The one thing
it can't end is a wait in the kernel: a thread caught by a FUSE share that
has hung (gvfs, kio-fuse) can't be stopped by anyone, so the process stays
behind as a zombie - with no window, and not keeping the app from starting
again - until the share answers or is unmounted.

## Credits

Tracklists come from [MusicBrainz](https://musicbrainz.org), whose release
and recording data is in the public domain (CC0), and covers from the
[Cover Art Archive](https://coverartarchive.org); both are run by the
MetaBrainz Foundation. Requests are spaced two seconds apart - MusicBrainz
asks for no more than one a second - and say which app and version they
come from.

Setlists come from [setlist.fm](https://www.setlist.fm), through its API,
which is free for non-commercial use with a key of your own. Wherever a
setlist is used it's credited, with a link to its page: under the search
in Detect Chapters, in the status bar when its names are applied, and in
the reports of Just Figure It Out and Identify Library. Nothing from it is
kept but the names you apply.

## Licence

DA Media Browser is free software: you can redistribute it and/or modify
it under the terms of the [GNU General Public License](LICENSE) as published
by the Free Software Foundation, either version 3 of the License, or (at your
option) any later version. It comes with no warranty. Each source file says
so in its `SPDX-License-Identifier` line. Copyright © 2026 Digital Archon.

The AppImage also carries Python, Qt/PySide6 (LGPLv3) and a few X11 helper
libraries (MIT), each under its own licence. ffmpeg, mpv and libbluray are
not bundled: they are the system's own.

## Development

```
.venv/bin/python -m pytest      # Qt runs offscreen, no display needed
.venv/bin/ruff check .
```

The Privacy Mode tests that run Tinfoil's own client, or its V3 verifier,
skip without them: install both (`PYTHON=.venv/bin/python
tools/install-private-mode.sh`) to run them too. Its verifiers (`core/dcap.py`, `nras.py`, `ethsig.py`,
`private_ai.py`'s TEE client, `sealed.py`) are kept line for line with DA
Assistant's, which they were ported from, and are tested against a real
attestation captured with Intel's and NVIDIA's collateral
(`tests/data/tee_attestation.json`) and forgeries of it.

The split that matters: **`mediabrowser/core/` never imports a GUI toolkit**
and holds everything with real logic — chapter/track matching, scanning,
storage, the mpv wrapper, the queue. `mediabrowser/gui/` is the only package
that imports PySide6. `tests/test_module_boundaries.py` enforces this, and it
is what let the app move from Tkinter to Qt by rewriting only the window.

Styling is a single stylesheet, `mediabrowser/gui/style.qss`, with the
palette documented at the top.

`packaging/appimage/build.sh` builds the AppImage. Downloads are pinned by
checksum and cached under `build/appimage/cache`, so a rebuild after a code
change is quick. Before packing it checks two things that have broken such
builds before: that nothing inside needs a newer glibc than the floor, and
that Qt's xcb plugin can resolve every library it loads.

The build is reproducible. Every download is pinned by sha256 - the Python
base (from python-appimage, or this project's v1.0.0rc1 release; see
below), the PySide6 and shiboken6 wheels (`requirements.txt`, installed with
`--require-hashes`), the setuptools that builds the app's package
(`build-requirements.txt`), the Debian libraries, and tagged releases of
appimagetool and the AppImage runtime. Every file's time is the last
commit's (`SOURCE_DATE_EPOCH`), every owner root, `.pyc` files are
hash-checked, and the build fails if anything inside names the folder it
ran in. A dirty working tree builds what's in it, stamped with the last
commit's time - release from a clean checkout. To bump PySide6, change both
wheels' versions and hashes in `requirements.txt` (PyPI lists the sha256 of
each file); `pyproject.toml` keeps a source install below 6.12, whose bugs
the AppImage stays clear of too.

python-appimage's builds of Python are replaced when CPython moves on, and
the pinned one's address then answers 404. So this project keeps the Python
base on a release of its own: 3.12.15 is on v1.0.0rc1 (and v1.0.0rc2), and
`build.sh` fetches it from there (`PYTHON_FALLBACK_URL`) when python-appimage
no longer has it, checked against the same sha256. **A release carries only
the app's AppImage and its `.sha256`**: with a second AppImage beside it,
AppImage managers such as Shelly can't tell which is the app and report no
update, as they did for 1.0.0rc1 and rc2. When the base changes, attach the
new one once, to a pre-release of its own (never "latest"), before it is
published - a published release can't be added to - and point
`PYTHON_FALLBACK_URL` at it.

Privacy Mode's client comes from `packaging/private-mode.lock`, every wheel
pinned by sha256 and installed for a fixed platform (manylinux_2_28,
CPython 3.12) whatever machine builds it. To move to a newer one, change
`packaging/private-mode.in` and run `packaging/lock-private-mode.sh`, which
resolves with a pinned, checksummed `uv` and holds anything the AppImage's
own `requirements.txt` pins to the same version; the build stops if the
two ever disagree.
