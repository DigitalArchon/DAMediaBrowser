# Security and privacy

How DA Media Browser handles your security and privacy: what leaves your computer,
where it goes and when, what is kept on it, and what the app cannot protect you from.
It describes the app as of 1.0.0rc3. The [README](../README.md) says how to use each
part; this document explains what each part does with your data, and points to the
README for the details.

## In short

What leaves this computer:

- **Only what Settings → Privacy allows.** There are five switches — MusicBrainz, the
  Cover Art Archive, setlist.fm, the AI and the AI's web search — and every one is off
  until you tick it. Each place in the app that sends checks its own switch right where
  it would send, so a path through the app that forgot to ask still sends nothing.
- **Never anything about a video or library marked Private.** Right-click it: the app
  still scans, plays and measures it, reads its own chapters and works on it here, but
  MusicBrainz, the Cover Art Archive, setlist.fm and the AI are sent nothing about it.
- **To the AI, when you press a button that asks it**: a video's chapter times, its file
  and folder names, a tracklist, and frames from it — a disc menu's pictures for **Read
  the Menu**; the titles for **Romanise Titles**. With [Privacy Mode](../README.md#privacy-mode)
  on, only to an attested private model.
- **To the provider you choose on the AI tab**: Nano-GPT, Chutes, Tinfoil, Anthropic or
  another OpenAI-compatible service, one endpoint at a time. How a request goes there
  follows from the address itself, whatever way it got into the settings: Tinfoil's
  every model and Chutes' `-TEE` models only end-to-end encrypted (see
  [Providers and privacy levels](#providers-and-privacy-levels)).
- **Attestation requests**, before anything is sent to a private model, to its service
  and to the services that vouch for the hardware: Intel and NVIDIA, and for nano-gpt's
  `private/` enclaves Tinfoil's and Sigstore's servers; for Tinfoil's own API, to
  Tinfoil's API alone. None of them is sent anything about your videos.
- **Only with Name the provider behind each TEE reply on**: the id of a reply's session,
  to RedPill (`api.redpill.ai`).

What does not:

- **Nothing is sent because a window opened.** Every control that sends says what and
  to whom before you press it; steps that run here say "on this computer". The one thing
  that goes by itself is a cover: once a video has been matched to a MusicBrainz release,
  its sleeve is fetched in the background if cover art is allowed.
- **No telemetry, analytics or crash reporting of its own, and no update check.** See
  [No telemetry](#no-telemetry) for what it does about the libraries it uses.
- **An API key goes only to its own service.** Each AI provider's to the address it was
  entered for (a Chutes key to Chutes' own three addresses), setlist.fm's to setlist.fm,
  and never to anyone else.
- **Your videos stay where they are.** The app only reads media files — ffprobe, ffmpeg,
  libbluray and mpv all only read — and writes nothing into a library folder.
- **What Was Sent is never written to disk.** Help → What Was Sent lists every request as
  it is made, in memory, and is gone when the app closes.

## The services it contacts

Every one of these is reached over https. Only the AI endpoint may be plain http, and
only on this computer, your local network or a Tor onion service (see
[The network rules](#the-network-rules)).

| Service | When | What it is sent | What it is not sent |
|---|---|---|---|
| MusicBrainz (`musicbrainz.org`) | **Search MusicBrainz** in Detect Chapters, **Just Figure It Out**, and Identify Library's MusicBrainz method — with its switch on | A search, usually the video's file or folder name, and the ids of the releases it finds; the app's name, version and project page, as MusicBrainz asks every application to say | Frames, chapters you named, any key |
| The Cover Art Archive (`coverartarchive.org`, and the Internet Archive, where it keeps the pictures) | In the background, for a video matched to a MusicBrainz release that has no cover beside it or inside it — with its switch on | The release's id, and the same name, version and project page | Anything else about the video. A video marked Private is never looked up, not even for its cover |
| setlist.fm (`api.setlist.fm`) | **Search setlist.fm**, **Just Figure It Out**, Identify Library's setlist.fm method, and **Test** on the setlist.fm tab — with its switch on | An artist's name and a date, year or place, usually from the video's name; your setlist.fm key | Frames, the Nano-GPT key |
| The AI endpoint: Nano-GPT (`nano-gpt.com`), Chutes (`llm.chutes.ai`, or `claude.chutes.ai`), Anthropic (`api.anthropic.com`), or another OpenAI-compatible service set on the AI tab | **Ask AI**, **Read the Menu** and **Just Figure It Out** in Detect Chapters, Identify Library's AI methods (and a video's right-click Identify), **Romanise Titles**, and **Test** on the AI tab — with the AI's switch on | Chapter times, file and folder names, tracklists and frames (or the titles to romanise), the model's name, and that provider's key: to Anthropic as its `x-api-key`, to everyone else as a bearer token | Anything for a video marked Private. In Privacy Mode: anything at all to the ordinary model. Chutes' `-TEE` models: anything in the clear (they go to `api.chutes.ai`, below) |
| Tinfoil's API (`inference.tinfoil.sh` alone) | The same buttons, with Tinfoil chosen; and its V3 attestation document, for a random nonce of the app's (no key), before a request once the attestation is five minutes old or past the deadline the document names, and on **Check Attestation** | Every request sealed end to end to Tinfoil's attested router (EHBP) - post-quantum, with ML-KEM-768 and X25519 - over a connection pinned to the TLS key its attestation binds; in the clear only the Tinfoil key and the request's headers. Tinfoil sees your account, the model, timing, sizes and cost | The text: only the attested router can open it. Nothing is fetched from GitHub, AMD, Intel, Sigstore or Tinfoil's other services for it: the document carries what it is checked against |
| Chutes' end-to-end encryption (`api.chutes.ai`) | Before each request to a Chutes `-TEE` model, and with it | Discovery of the model's instances (their keys and single-use nonces) and an instance's own evidence, with the Chutes key; the whole model's evidence for a nonce of the app's and Chutes' published measurements, with no key; then the request, sealed to one attested instance with ML-KEM-768, with the key, the model's and the instance's ids and the nonce in its headers. Chutes sees your account, the model, timing, sizes and cost | The text: only the instance the request is sealed to can open it, and its operator, a third-party miner, sees ciphertext |
| The AI endpoint's model lists | **List Models** and **List Private Models** on the AI tab and the Privacy tab; and for Tinfoil and Chutes, before a request with frames, to see whether the model can look at pictures; and nano-gpt's, after it refused a request in a way that may mean the model is gone, to say so (at most every ten minutes, and on What Was Sent) | For List Models, the key, if there is one, so that the prices are yours (Anthropic's list needs it) | Tinfoil's and Chutes' lists (`inference.tinfoil.sh/v1/models`, `llm.chutes.ai/v1/models`) are public and fetched with no key; so are nano-gpt's lists of its private and TEE models, for List Private Models, and its list after a refusal |
| A web search, which Nano-GPT runs for the model (Kagi by default, Perplexity or LinkUp) | When the AI is asked to look a show up, with the web search's switch on, on Nano-GPT's endpoint, outside Privacy Mode | Nano-GPT has the search provider search the web about the show — the artist, tour and venue | Never in Privacy Mode: Nano-GPT would have to read the request to search for it |
| nano-gpt's TEE checks (Privacy Mode, `TEE/` models) | Before an operation's first request, again before a request once that is 15 minutes old, on **Check Attestation**, and after each reply | For an attestation, the model's name and a random nonce — one for the model's own report and one for RedPill's gateway's; for a reply's check, its id or receipt id, and the route its headers named. The Nano-GPT key | Your videos: those go with the request itself |
| nano-gpt's Private Mode relay (Privacy Mode, `private/` models) | Before each request (a preflight that names the model), and with it | The request sealed end to end; nano-gpt sees your account, the model, when, how much and the cost | The text: only the attested enclave can open it |
| Intel (`api.trustedservices.intel.com`, `certificates.trustedservices.intel.com`) | When a `TEE/` model or a Chutes instance is attested, and by Tinfoil's client for an Intel TDX enclave behind nano-gpt's relay | Which platform the quote comes from, to fetch Intel's signed TCB information, revocation lists and quoting enclave identity | No key, nothing about your videos |
| NVIDIA (`nras.attestation.nvidia.com`) | When a `TEE/` model with GPUs, or a Chutes instance, is attested | The GPU evidence nano-gpt or Chutes relayed, with the nonce its quote binds; and a request for NVIDIA's public keys | No key, nothing about your videos |
| Tinfoil (`github-proxy.tinfoil.sh`, `kds-proxy.tinfoil.sh`) and Sigstore (`tuf-repo-cdn.sigstore.dev`) | When a `private/` enclave is attested: before an operation's first request, again once its attestation is five minutes old, and on **Check Attestation** | Requests for the router's latest release and its Sigstore record, for AMD's certificate for the enclave's processor, and for Sigstore's trust root | No key, nothing about your videos. A `private/` enclave's own report comes through nano-gpt's relay. Tinfoil's own API asks none of these: its document carries its own |
| RedPill (`api.redpill.ai`) | Only with **Name the provider behind each TEE reply** on (Settings → Privacy, off by default), after a `TEE/` reply whose signed receipt holds, at most once a session | The session's id, which the receipt names | Your videos and any key. It goes directly, not through Nano-GPT: RedPill sees this computer's internet address, or the proxy's, and that one of its models was used around then. See [Naming the provider](#naming-the-provider-behind-a-tee-reply) |
| Your web browser | When you click a link (setlist.fm's credit, About's) | The link, handed to the browser | A link to plain http on the internet is not opened at all |

Every request that carries anything about your videos is listed on Help → What Was Sent
as it is made, and so is each attestation, as one entry for all the services it asked,
and each lookup of RedPill's records; the model lists, which carry nothing of yours, are
not. The status bar's right-hand corner says where things can go now (see
[Seeing where things go](#seeing-where-things-go)).

## The network rules

- **https, or nothing.** An address is used only if it is https, or if it never leaves
  this computer or its local network (`localhost`, `127.x`, `10.x`, `172.16`-`31.x`,
  `192.168.x`, link-local and IPv6 unique local addresses, `.local` names), or if it is
  a Tor onion service. Any other plain http address is refused, with the reason, before
  a byte is sent. It is never rewritten to https for you, and certificates are always
  checked.
- **Plain http on your own network is not encrypted.** The app allows it, because that
  is how a model server on this computer or the one next to it is reached: the key and
  everything sent cross that network as they are, readable by anyone on it, a café's or
  a hotel's Wi-Fi too. So before the key first goes that way to another machine,
  Settings asks *Send the key unencrypted?*, No the default: at Save, where No goes back
  to the settings, and before Test, List Models or Check Attestation, where No sends
  nothing. A Yes is kept for that server. A key that was going there before this was
  asked is held back until you confirm it once (**Confirm…** under the key in Settings →
  AI; Save doesn't keep asking): nothing is sent with it, and the AI says why. Nothing is
  asked about one to this computer itself (`localhost`, `127.0.0.1`), which never leaves
  it. Give such a server an https address if it can have one.
- **An address is judged as written**, not by looking up where its name points. One
  with a space, a backslash or a control character in it is refused outright, and so is
  a plain http host with a `%` escape in it, since the parsers involved disagree on
  where such a host ends.
- **An address with a user name or password written into it** (`https://alice:secret@host/v1`)
  is refused, in words that repeat neither: the app sends neither, so it says so rather
  than send the request without them. The key goes in its own field.
- **Redirects.** Nothing that carries a key or what you send follows one: the AI's
  requests, model lists included, key or none; Privacy Mode's checks with the key, and
  its sealed requests; setlist.fm's; MusicBrainz's, whose searches name your videos; and
  NVIDIA's attestation service, which is sent the GPUs' evidence. A redirect would send
  the request on to wherever the server pointed, so it is an error saying where, without
  a password, and nothing is sent there; if the AI endpoint has moved, its new address
  goes in Settings → AI. Fetches that carry none of that — the Cover Art Archive's
  pictures, which it sends on to the Internet Archive, Intel's certificates and
  revocation lists, NVIDIA's signing keys, RedPill's session records — follow one only to
  an address that could have been used in the first place: never from https to plain
  http, and never from a server on the internet onto this computer or its network.
  Tinfoil's client's own fetches, and Sigstore's trust root, which Tinfoil's client checks
  the router's release with, follow one only to https, never from the internet onto
  this computer or its network, and never to an address the app would refuse (the module
  every DA app that uses the client shares); a refused one is named in the error.
  Tinfoil's client's fetches ask for gzip or deflate only, and read a reply to 32 MB at
  most (an error's or a redirect's text to 64 KB); Sigstore's trust root is read to the
  size its client allows each of its files, 5 MB at most, and a redirect's text not at all.
  Sigstore's trust root follows five at most, and if the versions of its client that the
  app expects are not the ones installed, so that its fetches cannot be held to this, the
  enclave is not attested and nothing is sent.
- **The environment's proxy** (`https_proxy`, `http_proxy`, `ALL_PROXY`) carries every
  request the app makes — the AI's, the lookups, the covers, the attestation services,
  RedPill's session records, Tinfoil's client — except to this computer and its own
  network, which are always reached directly. The app has no proxy setting of its own.
  A proxy the app's requests can't go through (SOCKS: use Tor's `HTTPTunnelPort`, an
  http proxy, instead) means nothing is sent, rather than sent around it. Plain http to
  an onion service goes only through a proxy on this computer. A proxy's own user name
  and password, if the environment gives one, go to that proxy; to one elsewhere over
  plain http, they cross the network as they are.

## Keys and passwords

- **One key per AI provider.** Nano-GPT's, Chutes', Tinfoil's, Anthropic's and another
  service's are each kept in its own keyring entry beside the server it was entered for
  (`nanogpt-api-key`, `chutes-api-key`, `tinfoil-api-key`, `anthropic-api-key`,
  `other-api-key`, each with its `-origin`), so switching provider and back loses none.
  Nano-GPT's is the entry the app has always had: a key saved there for another service
  before there were providers keeps working where it was entered for. A Nano-GPT key is
  never offered to Chutes, Tinfoil or Anthropic.
- **Chutes' key goes to Chutes' three own addresses**, `llm.chutes.ai`, `claude.chutes.ai`
  and `api.chutes.ai`, over https, and nowhere else: the one exception to "a key goes only
  to the server it was entered for", as its end-to-end encryption goes through
  `api.chutes.ai` whichever of the others the endpoint is. **Tinfoil's** goes only to
  `https://inference.tinfoil.sh`, and the attestation's fetches carry none.
- **The Nano-GPT and setlist.fm keys are kept in your desktop's keyring** (GNOME Keyring,
  or KWallet), under `da-media-browser`, never in a file. `NANOGPT_API_KEY` and
  `SETLISTFM_API_KEY` in the environment take their place. A key an older version left in
  `settings.json` is never read back, and goes the next time settings are saved. With no
  keyring, Settings says so, and the environment's key is the only one there is. A
  keyring that hasn't answered in 2 seconds (locked, its password prompt unanswered) counts
  as none until it does: no key is read from it, and Settings says a key couldn't be kept.
  A locked keyring is asked for its password only when you do something that needs a
  key - Unlock… in Settings → AI, saving a key, or a button that sends to the AI (Ask AI,
  Read the Menu, Just Figure It Out, Romanise, Identify's Start) - and one prompt at a
  time. Opening a window only asks whether it is locked, which raises no prompt, and says
  so; with the AI switched off in Settings → Privacy the key isn't read at all.
  `NANOGPT_API_KEY` is Nano-GPT's: it goes only to `https://nano-gpt.com`, and an AI
  endpoint elsewhere is sent the key saved for it instead, or none. `SETLISTFM_API_KEY`
  goes to setlist.fm alone, whose address is the app's own.
- **A password written into an address is never kept.** Settings won't save an AI
  endpoint whose address has one, and `settings.json` is always written without it,
  whichever window saves; the user name, if one is left, is still refused, and says how
  to put it right.
- **A network share's password belongs to your desktop's keyring.** The app connects a
  share through the desktop's own tools (`gio`, or KDE's), and keeps the share's address
  with the library without its password.
- **No message shows a key or a password.** Every message that names an address names
  it without its user name and password, and a key with a space, a line break or a
  character no key has in it is refused without being repeated.
- **Each key goes only to its own service.** Nano-GPT's goes to the AI endpoint alone —
  the requests, its model list, the TEE checks and Private Mode's relay — and never to
  Intel, NVIDIA, Tinfoil, Sigstore or RedPill. setlist.fm's goes to setlist.fm alone.
  MusicBrainz and the Cover Art Archive are sent no key.
- **A saved key doesn't follow a changed address.** The keyring keeps, beside the
  Nano-GPT key, the server (scheme, host and port) whose address it was entered with,
  and the key goes only there. Change the AI endpoint to another server and Settings asks
  once, *Use the saved key with …?*, No the default; with No, or with the address changed
  by hand in `settings.json`, the key isn't sent, and the app says why and how to put it
  right. A No is remembered for that server, so a later Save doesn't ask again (a
  question asked at every Save is soon answered Yes without reading): Settings → AI says
  the key is held back there, with **Ask again…**, and a key pasted for the new address
  is that address's. Test, List Models and Check Attestation, which send the key at
  once, ask every time, a server said No to included. A key saved by an older version
  takes the server of the address saved beside it. The key itself is never deleted for
  it. (Up to 0.23.0 `NANOGPT_API_KEY` in the environment went wherever the address
  pointed.)

## AI models

### Providers and privacy levels

The AI tab's **Provider** list — NanoGPT, Chutes, Tinfoil, Anthropic, Other — fills in
the one endpoint's address. Nothing else about a provider is stored: which one an address
is, the protocol it speaks, whether it is sealed, where its key may go and what its
models' privacy is are read from the address each time, whether it was chosen there,
typed by hand or left in an older `settings.json`. When in doubt, sealed: a host under
`tinfoil.sh` is Tinfoil's sealed API whatever else is said, and a Chutes model whose id
may end `-TEE` is one.

Every model is at one of three levels, the same in every DA app:

- **Highest privacy**: end-to-end encrypted to an attested enclave whose software is
  measured — nano-gpt's `private/` models, and every model on Tinfoil's own API.
- **Partial privacy**: attested, but with a gap in what is proved — nano-gpt's `TEE/`
  models, whose text passes nano-gpt's gateway in the clear, and Chutes' `-TEE` models,
  encrypted all the way to a key that rests on software Chutes signs.
- **Not private**: every other model, Chutes' others and Anthropic's included, whose
  provider can read your text.

The level is shown where each model is chosen, in the status bar and on What Was Sent.
A window that has asked the AI goes on only to a model at its level or higher: Detect
Chapters, its answer in hand, changed in Settings to a less private model — a `private/`
or Tinfoil model to an ordinary one or to Chutes — sends nothing more, whichever of its
buttons would send it (chapters, the menu, titles, MusicBrainz's help), and says so in
words naming both levels; it is opened again for the other model. Each run of Identify
Library and each window opened is held to the settings it began with.

A model whose provider's own list says it cannot look at pictures (Tinfoil's and
Chutes' lists say) is never sent frames: the request is refused before anything goes.

### Ordinary models

The endpoint on the AI tab receives everything in the request, and can read it, and so
can whoever it passes it on to: for Nano-GPT, the provider that runs the model. What
they keep is up to their own policies. A `private/` model is never sent this way: the
plain path refuses one however it is written.

### Privacy Mode

[Privacy Mode](../README.md#privacy-mode) (Settings → Privacy, under *Send videos to the
AI*) sends the AI's requests only to the private model set beside it, attested before
anything is sent to it: a `private/` or `TEE/` model on Nano-GPT, any model on Tinfoil,
or a `-TEE` model on Chutes (only with Strict off: it is always partial). With Anthropic
or another service as the provider, Privacy Mode has no model to use, and sends nothing. An operation's privacy is fixed when it starts — a Detect
Chapters window opened, an Identify Library run — and only ever tightens: switch Privacy
Mode on, or the AI off, and a run already going sends nothing more to the ordinary
model. Settings, and Stop, are looked at again as each request goes: after an enclave's
attestation, and before one that was refused is asked again. There is no web search in Privacy Mode, and if the private model cannot be used,
nothing is sent: it never falls back to the ordinary one.

### Tinfoil (preliminary)

With Tinfoil chosen, every model goes only end-to-end encrypted, Privacy Mode or not.
Before anything is sent, Tinfoil's router is attested with Tinfoil's V3 attestation
format, which its routers alone accept from January 2027: the app fetches the
attestation document from `inference.tinfoil.sh` itself - the address the key is for -
for a fresh random nonce, through its own connection (https only, no redirect followed,
gzip or deflate at most, 4 MB and a minute at most, no key), and checks it on this
computer with Tinfoil's verifier, tinfoil 0.16.1, in a process of its own: the hardware
report (AMD SEV-SNP or Intel TDX) against the vendor's roots, the release against its
Sigstore record, pinned to the router's repository, and the document bound to the app's
nonce, naming a TLS key and the keys to seal to. The document carries the certificates
and records it is checked against, so nothing else is contacted for it: not GitHub, AMD,
Intel, Sigstore or Tinfoil's other services. Its release is the one that record names;
whether it is Tinfoil's latest is not looked up on this path. The whole attestation is
given three minutes, the check itself 30 seconds. Without the verifier (from source,
`tools/install-private-mode.sh` installs it; the AppImage carries it) nothing is sent,
and nothing falls back to the older attestation.

Each request is then sealed on this computer with ML-KEM-768 and X25519 (post-quantum) to
the key the document offers for it, or, only where this computer's cryptography library
has no ML-KEM, to its X25519 key; a post-quantum key that does not check out is refused,
never passed over. The app says which: "post-quantum" or "X25519 only", in Settings'
**Check Attestation**, the provider's label, Detect Chapters' answer, each reply's mark
and every request in **Help → What Was Sent**. The request goes to
`https://inference.tinfoil.sh/v1/chat/completions` over a connection pinned to the TLS
key the document binds: the key is checked as the handshake completes, before a byte of
the request leaves, behind a proxy's tunnel too, and a mismatch sends nothing and attests
again. Only a reply that came back sealed is opened, and a stream only with its end. The
attestation is used again for five minutes at most, and never past the deadline the
document names. The model list and the document are the only requests sent unsealed, and
carry no key. The prompt cache's secret is the app's own, random, held in memory for the
operation alone. Tinfoil sees your account, the model, timing, sizes and cost, never the
text. What the app does not check: that the router hands your request only to attested
model enclaves, which is its published code. Labelled preliminary, as SealedLore labels
it: built against Tinfoil's public captures and tried with its author's account.

### Chutes' `-TEE` models (preliminary)

A Chutes model whose id ends `-TEE`, on any of Chutes' addresses, goes only end-to-end
encrypted, Privacy Mode or not, sealed by this app's own client — Chutes' own Python
client checks nothing, so it is not used. For each request:

- Chutes is asked for the model's instances, at most five, each with its ML-KEM-768 key
  and single-use nonces, with the Chutes key. Every instance not attested in the last 15
  minutes (time asleep included) is attested: its Intel TDX quote up to Intel's root, no
  debug enclave, for a fresh nonce of the app's; the quote's report data binding that
  instance's key to the nonce; its GPUs' evidence through NVIDIA; and its measurements
  among the sets Chutes publishes. An instance that falls short, or whose GPUs NVIDIA did
  not vouch for, is left out, said, and never sealed to; with none left, nothing is sent.
- The request is sealed to one attested instance with ML-KEM-768 and ChaCha20-Poly1305,
  from the `cryptography` package already pinned (51.0.1): nothing new is installed, and
  where the `cryptography` in use has no ML-KEM, Chutes' encrypted models are refused in
  words. Each nonce is used once and never again.
- The reply streams, each piece opened with a key made for this request and held to its
  number: a piece dropped, repeated or out of its place, or a stream that ends before its
  sealed end, is refused in words, and a seal that does not hold has every instance
  attested again before anything more is sent.

It is always **partial privacy**, and Strict refuses it: the program in each instance
that makes, binds and uses the key — Chutes' aegis library, `chutes-aegis.so`, a closed
binary — is admitted to the machine by Chutes' signature, not measured, and the
measurements it is held to are Chutes' own published list, not rebuilt here. Chutes sees
your account, the model, timing, sizes and cost; the instance's operator, a third-party
miner, ciphertext. Chutes allows 60 evidence calls a minute for all its users together,
so attestations are kept for their 15 minutes across the app's windows and a limit
reached is waited out within the attempt's three minutes, or refused in words. Chutes'
other models go in the clear, like any provider's.

### Anthropic

With Anthropic chosen, requests go to its own Messages API, `api.anthropic.com/v1/messages`,
spoken natively: the key as `x-api-key`, streamed, the answer read only so far. Chutes'
open-source proxy of it, `claude.chutes.ai`, takes the Chutes key as a bearer token
instead, and a `-TEE` model is never sent through it in the clear. Not private: Anthropic
reads what is sent.

### End-to-end encrypted models (`private/`)

nano-gpt's Private Mode models run in enclaves operated by Tinfoil. Before anything is
sent, the enclave is attested: its hardware report (AMD SEV-SNP or Intel TDX) against
the vendor's root, and its software release against Sigstore's record of Tinfoil's
releases (one older than the latest is named). Each request is then sealed on this
computer to a key only that enclave holds (X25519, which the marks say), and the reply
comes back sealed the same way. nano-gpt relays ciphertext: it sees your account, the
model, when, how much and the cost, never the frames or the names. nano-gpt's relay
serves only Tinfoil's older attestation format, so these models are attested with it, as
before, until nano-gpt's relay serves the V3 format; Tinfoil's own API uses V3 already
(above).

- The enclave is attested again before a request once its attestation is five minutes
  old (time the computer spent asleep counts), and when it says its key has changed.
- Nothing is ever sent unsealed, and nothing falls back to the plain endpoint: the
  transport under the sealing refuses anything that wasn't sealed. Only a successful
  reply that came back sealed is opened; anything else is refused unread.
- No code from nano-gpt runs: the app uses Tinfoil's own client, pinned by hash, which
  the AppImage carries and `tools/install-private-mode.sh` installs from source.
- Before a `private/` model is first used, it is looked up in nano-gpt's public list of
  them, with no key, so that a retired model is never sent anything.

### TEE models (`TEE/`)

A `TEE/` model runs in a trusted execution environment, but **what is sent passes
nano-gpt's servers in the clear**, so nano-gpt can read it: the frames, the names, the
tracklist. Attestation shows where the request is answered, not that nano-gpt cannot
read it. For a request that should be sealed end to end, choose a `private/` model.

**Before anything is sent**, the model is attested with a fresh random nonce. Its Intel
TDX quote is verified the way Intel's own Quote Verification Library does it, up to
Intel's root, which is pinned in the app; the GPU evidence goes to NVIDIA's attestation
service with the app's own nonce, and NVIDIA's signed verdict is checked in turn; and
RedPill's gateway's own report is asked for at the same time, with a nonce of its own.
Anything forged, revoked, for another nonce, from a debug machine, or Intel's
information arriving unreadable, is refused, and nothing is sent. What could not be
checked, or is not current, is shown in amber, and its tooltip (on Check Attestation's
result, on an answer's note) and What Was Sent say what each such shortfall costs.

**What is attested** depends on who serves the model, and Check Attestation, What Was
Sent and the line after an answer say which, first of all, with what that leaves to
someone's word:

- **RedPill's gateway** (most `TEE/` models, which RedPill serves): it reads **TEE gateway
  attested**. The gateway passes each request on to the machine that runs the model,
  and that machine is not attested by this app: that it is a verified TEE is the
  gateway's word, in each reply's signed receipt. The GPUs NVIDIA vouched for are not
  tied to the gateway's quote, so they may be another machine's: *GPUs not tied to the
  quote*. A model attested through the gateway alone — its own report relayed for a
  nonce that isn't the app's, or timing out — has no GPU evidence of its own either.
- **Chutes' instances** (models Chutes serves itself): every instance that could answer
  is attested, each tied to its own GPUs. They sign no replies, so nothing shows which
  instance answered a request. Some models Chutes serves first are answered by RedPill's
  gateway now and then, so the gateway is attested too.
- **One enclave** not known to be either: the one whose key signs the replies.

**What attestation does not prove**: which software runs (no measurement in a quote is
compared with a published one); what was sent (a reply's record hashes the request as
nano-gpt passed it on); the model's own machine, where RedPill's gateway answers; and
that the GPUs are the attested machine's.

**Again every 15 minutes**: a model is attested again before the next request once its
attestation is 15 minutes old, time asleep included. **And after a reply whose check
failed** (below), whatever the settings: its model is attested again before it is sent
anything more, and the mark's tooltip says so. An attestation is given three minutes in
all; one not done by then is refused. While a model is being attested, a request to it
waits; while it is refused, nothing is sent to it. Evidence in a shape the app can't read
is refused, never taken for a pass.

**Each reply is checked**, where its provider signs one. The request is streamed, every
byte of the reply is hashed as it arrives, and the reply is checked against the record
nano-gpt keeps of it, signed by the attested key:

- *✓ TEE, verified*: the attested key signed the record of the exact bytes that came,
  and RedPill's receipt for it holds: for the same reply, served after
  this request was sent (so not an earlier reply handed back), and saying the machine it
  came from was verified. The receipt's time is held to this computer's clock, give or
  take five minutes, so a clock that is far out makes replies fail their check.
  Since December 2026 nano-gpt takes one field out of every reply of a model RedPill
  serves, after it was signed: the price RedPill charged. The app looks for that price,
  on this computer and asking nobody, and puts it back in the bytes that came. A price
  that gives them the signed hash proves that the field was all that was missing: the
  hash covers every byte, and nothing but a number called `cost`, in the reply's token
  counts, is ever put in. The mark's tooltip says when this was done.
- *TEE, signed, text not compared*: signed by the attested key, but the bytes cannot be
  compared, as nano-gpt rewrites the model's replies (`TEE/gemma-4-31b-it`, the only one).
  What was changed is then nano-gpt's word.
- *⚠ TEE, check failed*: signed by another key, for bytes that differ in more than that
  price, or its receipt does not hold (another key, another reply, one served before this request was sent, or a model
  that was not verified).
- *⚠ TEE, not verified*: no record could be read — Chutes signs none, or the check could
  not be made — or the text could not be compared with it: the reply was cut short and has
  no whole, or nano-gpt said it changed the reply and the price couldn't be found in the
  three seconds given to it. Nothing then shows that the enclave wrote it. A reply also
  reads this when its record comes with no receipt, or one the attested keys can't be held
  to: only the receipt says when the reply was served, and that the model's own enclave
  answered.

The mark is shown after **Test** on the AI tab and under Detect Chapters' answer, whose
tooltips say what it means and what is someone's word, and on Help → What Was Sent.

**What was sent is marked too.** On What Was Sent, a request to a `TEE/` model reads
*received by the attested TEE* only once the record of its reply, signed by the attested
key, shows it (verified, or signed). Otherwise it reads *⚠ not shown to reach the
attested enclave*: nano-gpt routes each request, Chutes signs no replies, and a model may
be served elsewhere when its provider is busy.

**Strict** (Settings → Privacy, off by default) refuses any enclave that proved less
than it could — anything that would be shown in amber — and sends nothing to it. As
nano-gpt's models are in Nov 2026, that leaves `private/` models and the `TEE/` models
Chutes alone serves. Strict also attests a model again before sending it anything more
after a reply the attested keys were to sign that fell short of verified, as every run
does after one whose check failed; the mark's tooltip says so.

### Naming the provider behind a TEE reply

**Name the provider behind each TEE reply** (Settings → Privacy, under Strict, off by
default) shows which provider RedPill's gateway passed a reply on to — Phala, Fortanix,
NEAR AI, 0G, Tinfoil's router — beside its mark: *✓ TEE, verified · run by Phala*.

- **What it costs you.** After a `TEE/` reply whose signed receipt holds, the app asks
  `api.redpill.ai` for its public record of the session the receipt names. That request
  goes to RedPill directly, not through Nano-GPT (through the environment's proxy, if one
  is set), so RedPill sees this computer's internet address, or the proxy's, and that one
  of its models was used around then — which Nano-GPT's relay otherwise keeps from it.
- **What it sends.** The session's id alone: never anything about your videos, never a
  key.
- **How much.** Each session's record is read once while the app runs (a session lasts
  about an hour), never more than 1 MB of it, and never for a model Chutes serves
  itself, whose records are megabytes each and change from one reply to the next.
- **What it is worth.** The record is believed only if its SHA-256 is the session id the
  attested gateway signed in the receipt, and the reply was served within the session's
  time. What it says is still RedPill's word: this app does not check that machine. A
  record that cannot be read or believed names nobody, and the tooltip says why; the
  reply's mark never changes for it.
- **When it applies.** Like the rest of Privacy Mode, it only ever tightens a run: a
  reply's provider is looked up only if the setting was on when the run began — a Detect
  Chapters window opened, an Identify Library run — and is still on at that reply.
  Switched off, nothing more is looked up, at once, in a run already going too; switched
  on, it applies from the next run. While it is on, the status bar and What Was Sent name
  RedPill among the places things can go, and each lookup is listed as it is made.

## Seeing where things go

- **The status bar's right-hand corner** says where things can go now — "Online:
  MusicBrainz · Covers · AI, not private", "AI, sealed end to end, highest privacy",
  "AI, sealed end to end, partial privacy" (Chutes) or "AI, TEE attested first, partial
  privacy", "Nothing goes online" — and hovering it lists each place, with why one is
  off. Each time something is sent, it says where for a few seconds.
- **Help → What Was Sent** lists every request since the app started, as it is made: to
  whom, what it carried, how it travelled (in the clear over https, to a TEE model
  attested first, or sealed end to end), whether it went, and which window or run it was
  for — and for the AI, the words it was sent, the frames left out. A request is listed
  the moment it goes, as waiting, and its row is brought up to date when its answer,
  failure or Stop comes; one stopped says so, and whether it had gone. An attestation is
  listed with what it attested. Above the list it says where things can go from now on.
  **Copy** puts the list on the clipboard; the list is kept in memory only.
- **Every control that sends says where first**: Detect Chapters' buttons, Identify
  Library's methods and its estimate, a video's right-click *Identify (Asks MusicBrainz
  and the AI)* or *Identify (On This Computer)*, Romanise Titles, and Settings' List
  Models, Test and Check Attestation.

## No telemetry

DA Media Browser contains no telemetry, analytics or crash reporting of its own, and has
never sent any. Some of the libraries it uses have reporting built in, which stays off
unless something outside the app switches it on, and the app never does. It closes the
known ways to, removes identifying headers from its requests, refuses to start when known telemetry code was loaded into it
first, and its build checks that no known reporting package ships. Its check command
reports what it can see in a running copy; it can't prove that nothing else on your
computer reports.

- **Its requests name only the app.** The requests you do make go with a fixed
  `User-Agent: DigitalArchon`, not one naming the library, Python or their versions
  (`Python-urllib/3.12`, `python-httpx/0.28`, `python-requests/2.34`), and without the
  headers with which an SDK describes itself or your computer: Tinfoil's client's
  `Tinfoil-SDK` and `Tinfoil-SDK-Version` are taken off, and Sigstore's trust root is
  fetched with the same fixed name. MusicBrainz, its Cover Art Archive and setlist.fm are
  asked with the app's name, version and address, as their rules ask, which say nothing
  of your computer.
- **Settings that could switch it on are cleared.** As it starts, before anything else, the app
  takes out of its environment the variables it knows can switch telemetry on (`OTEL_*`,
  `FASTAPI_OTEL_*`, `SENTRY_*`, `LOGFIRE_*`, `DD_*`, `NEW_RELIC_*`,
  `ANTHROPIC_OPEN_TELEMETRY_*`, a `NODE_OPTIONS` or `PYTHONPATH` that loads a tracer, and
  `SSLKEYLOGFILE`, with which TLS libraries write down the keys that open their encrypted
  traffic), and sets the off switches libraries and programs honour (`OTEL_SDK_DISABLED`,
  `DO_NOT_TRACK`, `DISABLE_TELEMETRY`, `PYDANTIC_DISABLE_PLUGINS` and others). mpv,
  ffmpeg and ffprobe and the app's helpers inherit that. A distribution's crash reporter
  (apport, ABRT) is taken off as Python's exception hook, and OpenTelemetry, where it is
  installed at all, is held to its no-op parts.
- **What it opens for you keeps your settings.** Your browser on a link and your file
  manager on a folder are started with your environment as it was before the app changed
  its own: an `OTEL_` setting you made for your own tools is yours.
- **It refuses to start with known telemetry code loaded into it first.** If something on
  your computer loads such code into every Python program (a `sitecustomize`, a `.pth`
  file, `PYTHONPATH`), the app doesn't start, and says what it found.
- **No known reporting package ships.** None of the packages known to exist to send
  telemetry is in any of the app's locks or in the AppImage: the build stops if one is.
- **A check you can run.** `DAMediaBrowser-*.AppImage --check-telemetry` (or
  `mediabrowser --check-telemetry` from source) reports what it can see in that copy of
  the app, without opening the window: any switch left in its environment, an off switch
  not set, known telemetry code loaded. It can't prove that nothing else on your computer
  reports.

What the app does contact without you pressing a button each time is in
[The services it contacts](#the-services-it-contacts): the checks of a private or TEE
model before a request, the model lists it reads to see whether a model can look at
pictures, and covers for videos it has just identified, each only where Settings →
Privacy allows it.

## What is kept on this computer

| What | Where |
|---|---|
| Your libraries' records: chapters, names, what was matched | `~/.local/share/da-media-browser/libraries/` (or under `$XDG_DATA_HOME`), with a backup of a record before it is merged, moved, restored into or forgotten |
| Covers | `~/.local/share/da-media-browser/artwork/` |
| Settings | `~/.local/share/da-media-browser/settings.json` |
| Each AI provider's key and the server it was entered for, and the setlist.fm key | your desktop's keyring, under `da-media-browser` |
| Tinfoil's client and its V3 verifier, when the app runs from source | `~/.local/share/da-media-browser/private-mode/` and `~/.local/share/da-media-browser/tinfoil-v3/` |
| Sigstore's trust root, once a `private/` model has been attested | Tinfoil's client keeps it in `sigstore-python`'s own folders, `~/.local/share/sigstore-python` and `~/.cache/sigstore-python` |
| Screenshots you take (`S`) | `Pictures/DA Media Browser` |
| Exports you make (catalogs, chapters, songs as audio) | where you choose — never inside a library folder |

The data folder and every folder in it are readable only by you (`0700`, made so also
when they are there already), and the app's own files in them only by you (`0600`): they
name every video in every library. Every file the app writes, renames or deletes is
checked first to be inside it, so even a bug can't reach a video. Each is written whole or
not at all: to a file of its own beside it, flushed to the disk, then put in its place, so
a crash or a power cut never leaves settings, a library's record or a cover half written;
the chapters, catalogs and songs you export are written the same way, with the
permissions any new file of yours has.

Choosing a folder or a file in the app's file dialogs leaves your desktop's list of recent
files as it was: on GNOME, Cinnamon and the other desktops where the dialog is GTK's, GTK
adds everything chosen in it to `~/.local/share/recently-used.xbel`, which every program
can read, and the app puts the list back, byte for byte, a moment later - also where GTK
writes it before your choice reaches the app, as a name typed into a Save dialog can. A
change another program makes to the list in the quarter of a second around your choice is
lost, as GTK's own write would lose it. Nor do the dialogs write the folders they visit
into `~/.config/QtProject.conf`, the settings every Qt program shares: they remember folders
only until the app closes, in a folder of the app's own in your session's runtime folder,
which the next start removes if a crash left it (one left by a run in a sandbox of its own,
such as firejail's, stays until you log out: no other run can tell that it is gone). Inside
firejail the app uses Qt's own file dialogs, which add nothing to the list: the desktop's
would stop the app at the first one, as GTK may not start its icon loader's sandbox there.

Kept in memory only, and gone when the app quits: What Was Sent, the frames taken from
a video, the audio levels and stage lighting measured, what each enclave proved (Chutes'
instances' for 15 minutes, across windows), Tinfoil's and Chutes' public model lists (for
an hour at most), and the RedPill session records read (64 at most). A crash writes none of it to disk: as it
starts, the app asks that no dump of it hold its memory, makes itself one the system's
crash collector won't dump, and sets its core size limit to 1, at which the kernel gives a
dump up altogether (at 0 it still hands one to systemd-coredump); mpv and ffmpeg, started
from it, keep the limit and the first of these. mpv's control socket is kept in your session's own runtime folder, which no
other user can enter, where there is one.

## Other protections

- **Your libraries live on a NAS, as most do.** Nothing reads a whole file or loads the
  network by itself: measuring a video's audio (**Show Audio Levels** in Manual Edit,
  Detect Chapters' own measuring, Just Figure It Out's) happens only when you ask, says
  what it is doing, and can be stopped. What runs by itself is cheap: a scan's look at
  each file's own information, and for a video with no cover found elsewhere, one frame
  from its middle.
- **Locked and Private.** A video or library marked Locked is changed by nothing — no
  renaming, no naming, no Identify, and a rescan keeps it as it is. One marked Private
  goes nowhere, as above.
- **Links** say on hover what they open, and open in your web browser only when you
  click them; one to plain http on the internet is not opened at all.
- **The programs the app starts are your computer's own** — mpv, ffmpeg and ffprobe,
  `gio`, the browser a link opens in, the file manager a folder opens in — and get the
  environment they would have had anyway: not the AppImage's library path or the trust
  store it points its own Python at, nor the display platform the app chose for itself
  (X11, for Manual Edit's video).
- **What comes from outside is read with limits.** JSON — a server's answer, a catalog
  you import, a settings file edited by hand — nested deeper than 200 levels is refused
  as JSON that couldn't be read, never a crash; a settings file in another shape reads as
  the defaults. An answer is read only so far: 32 MB at most (a cover 20 MB), an error's
  64 KB, a line of a stream 32 MB, and a redirect's body not at all. The app asks for
  answers compressed with gzip or deflate alone, and every limit counts the bytes
  unpacked, so a small download can't unpack to gigabytes; one compressed any other way,
  or damaged, is refused.
- **What nano-gpt's TEE gateway or Private Mode's relay writes** in an error is shown on
  one short line, without line breaks or characters you could not see, and never as the
  model's words: nothing vouches for it.
- **Builds can be checked.** Every AppImage can be rebuilt from its source and compared
  byte for byte with the one published, and everything in it, Tinfoil's client too, is
  pinned by hash; see [the README's AppImage section](../README.md#appimage).

## Limits

- **The AI endpoint sees what you send it**, except a `private/` model's relay, which
  sees ciphertext. What it keeps is up to its own policy.
- **A `TEE/` model's request passes nano-gpt in the clear.** Attestation shows genuine,
  current hardware holding a key bound to this app's nonce. It does not show which
  software runs, and where RedPill's gateway answers, the machine that runs the model is
  the gateway's word.
- **End-to-end encryption rests on the enclave**: on Tinfoil's software, measured and
  checked against its published release, and on AMD's or Intel's hardware and the keys
  they vouch for. nano-gpt's `private/` models are sealed with X25519 alone, which a
  future quantum computer could open from a recording; Tinfoil's own API seals
  post-quantum. nano-gpt, or Tinfoil, still sees your account, and when, and how much,
  you send. That Tinfoil's router passes a request only to attested model enclaves is
  its published code.
- **Chutes' end-to-end encryption is partial**: that only the model reads your text rests
  on Chutes' signed, closed key-holding program and its own list of measurements.
- **MusicBrainz, the Cover Art Archive and setlist.fm see what they are asked**, and this
  computer's internet address (or the proxy's), as any website does.
- **Plain http on your own network is not encrypted** (see
  [The network rules](#the-network-rules)).
- **Anything running as you on this computer** can read your libraries' records, the
  settings and the keyring once it is unlocked, and can change the app or how it is
  started. The running app's memory it can't read through a debugger or `/proc`: being
  undumpable keeps them out, short of root's powers.
- **Answers are written by language models**, and setlists and tracklists come from
  public databases: any of them can be wrong.

## Reporting a security problem

See [SECURITY.md](../SECURITY.md): how to report a vulnerability privately, and what is
in scope.
