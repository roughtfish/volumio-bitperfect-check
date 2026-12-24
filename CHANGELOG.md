# Changelog

All notable changes to this project are listed here. The version number is shown at the bottom of the now-playing page's settings page, and the installer reports it when it finishes.

Version numbers follow the pattern **major.minor.fix**:

- **Fix** (1.0.**1**): bug fixes only
- **Minor** (1.**1**.0): new features that work with your existing settings
- **Major** (**2**.0.0): changes that need you to redo part of your setup

To update, run the installer again. Your settings are kept.

## 1.16.4 (24 December 2026)

### Fixed

- Accented names now match ("Beyoncé" and "Beyonce"), and names in other alphabets are no longer ignored. Discogs tracklists are fetched again after this update.
- A failed Discogs price lookup is retried after a few minutes, instead of showing "No vinyl pressing found" or "No copies for sale".
- A failed band logo download is retried, instead of saving the artist as having no logo. If you have a band missing its logo, tick "Clear cached logos" once.
- The TV page no longer waits while the server is connecting to the TV.
- A record is no longer queued again while its price is being fetched.
- "On This Day" tries again if your history could not be read.
- `check-volumio.bat` names Koito, not Last.fm, when your history comes from Koito.

## 1.16.3 (23 December 2026)

### Fixed

- Less to redraw when the track changes, to stop the spinning record stuttering: its shadow now sits still behind it, and the disc and label have their own layers.
- A momentary stop between tracks no longer pauses the record (or CD or cassette reels). As a result they keep turning for about 2 seconds after you pause.

## 1.16.2 (22 December 2026)

### Fixed

- With lyrics on, the HDMI picture now comes back while the idle screen is showing.
- The play counts panel and "On This Day" name the source in use (Koito or Last.fm) instead of always saying Last.fm.
- Lyrics and play counts are no longer looked up a second time while the first lookup is still running.
- After skipping through several tracks, lyrics for the one playing are looked up first.
- "Connect to Last.fm" shows its confirmation page again instead of dropping the connection.
- Turning on "Allow lyrics" takes effect on the track already playing.

## 1.16.1 (22 December 2026)

### Changed

- When a track has no lyrics (or is instrumental, or the lookup fails), the message shows for 4 seconds and then the cover comes back, along with the HDMI picture if it was on. Lyrics stay switched on and reappear on the next track that has them. Press Yellow to see the message again, and again to switch lyrics off.

### Fixed

- In the webOS app, a page reload with lyrics already switched on could leave the HDMI picture drawn over them.

## 1.16.0 (22 December 2026)

### Added

- **Lyrics.** Press **Yellow** on the TV remote (or **L** on a keyboard, or click the album cover) to show the song's lyrics in place of the cover. Press again for the cover. Lyrics come from LRCLIB (free, no account), are looked up and cached by the page's server, and scroll in time with the music when synced lyrics exist (plain lyrics scroll by progress). Off by default: tick **Allow lyrics** on the settings page. A **Timing** setting nudges the lyrics earlier or later.
- The webOS app is now 1.3.0 and passes the Yellow button to the page. The HDMI picture steps aside while lyrics are showing. Package and install the new app to use Yellow on the remote; the included `.ipk` is the new build.

## 1.15.1 (11 December 2026)

### Added

- **Full-screen HDMI picture** (webOS app 1.2.0). Click the HDMI picture with the Magic Remote pointer, or press **OK**, and it fills the screen, for when you need to read something on it. Press **Back** to put it back in the cover's place. The page stays open underneath, so going back is instant.

## 1.15.0 (11 December 2026)

### Added

- **HDMI input in place of the cover** (webOS app 1.1.0). In the Now Playing app on an LG TV, press **Red** to show the TV's HDMI 3 input where the album cover would be, and Red again to bring the cover back. The whole 16:9 picture is fitted inside the cover's square, nothing cropped, and it follows the cover on the playing and idle screens. The app remembers the choice. If HDMI 3 has no picture, the cover comes back and a short message says why. The page only reports where its cover is; the app draws the picture, because only an installed app can open the TV's inputs. To use another input, change `HDMI_INPUT` in `index.html` and repackage the app.

## 1.14.0 (11 December 2026)

### Added

- **Koito as the data source for play counts.** Last.fm only gives API keys to Pro accounts, so the page can now read your history from a self-hosted [Koito](https://koito.io) server instead. Under **Data source** on the settings page, choose **Koito** (the new default) or **Last.fm**, and enter your Koito address. Nothing needs signing in: the page only reads your public listening history, and makes the requests itself, so Koito needs no changes. Play counts for the track, album and artist, and the first and last time you played it, work as before. The same song can exist more than once in Koito, so every matching entry is counted. "On this day" uses Koito too.

### Changed

- **With Koito, the page no longer scrobbles.** Your own scrobbler sends the plays (including Tidal Connect), so the page's Last.fm scrobbling and **Connect to Last.fm** are switched off and nothing counts twice.
- Scrobble confirmations and the missed-scrobble warning check Koito's newest listens, and say **Scrobbled by Koito**.
- The status dot says **Koito: lookups failing** if Koito can't be reached.
- **If you use Last.fm:** choose **Last.fm** under Data source after updating, because the default is now Koito.

## 1.13.0 (1 December 2026)

### Changed

- **"Up next" slides when it doesn't fit**, instead of being cut off with "…". It waits a few seconds, slides left until the end shows, pauses, and glides back. A list that fits stays still.
- The version number sits a little lower, so it no longer runs into the "Up next" line.

## 1.12.1 (1 December 2026)

### Changed

- When Last.fm refuses a request, the settings page and `/api/scrobble` now show Last.fm's own reason, such as "Pro Required", instead of just "HTTP Error 403: Forbidden".

## 1.12.0 (1 December 2026)

### Added

- **Use Last.fm** on/off switch at the top of the Last.fm section of the settings page. Unticked, it stops play counts, "On this day", scrobble confirmations and scrobbling, but keeps your username, keys and connection saved, so ticking it again brings everything back.

### Note

From 1 December 2026, Last.fm only accepts API keys whose owner has a Last.fm Pro subscription. Without Pro, every Last.fm feature of this page fails with "HTTP Error 403: Forbidden" (Last.fm's own reason is "Pro Required"). Either subscribe to Pro, or untick **Use Last.fm**. Scrobbling done by apps such as Tidal uses their own keys and isn't affected.

## 1.11.1 (18 November 2026)

### Fixed

- **Band logos missing for many artists.** Fanart.tv's HD logos were being skipped, and Fanart.tv stopped taking the older standard ones years ago, so most artists added since had no logo. HD and standard logos are now ranked together by likes. Tick **Clear cached logos** once so artists already looked up are tried again.
- **No band logo on tracks with several artists**, such as "Jason Isbell and the 400 Unit, Jason Isbell". When the whole name isn't one artist, the first name is used. A real name with a comma in it, such as Crosby, Stills, Nash & Young, is kept whole.
- Interlaced PNG logos are no longer refused. That check was added while chasing a problem that turned out to be the TV's browser cache.

## 1.11.0 (14 November 2026)

### Added

- **Band logo instead of the artist name.** Under **Where the logo goes** in the Band logos section, choose **Instead of the artist name** to show a larger logo on its own where the name would be. Artists without a logo still show their name, and the name stays until the logo has loaded and comes back if it fails. **Beside the artist name** is still the default.
- **Still show the name for these artists**: a list for logos that are a symbol and don't spell out the name. Those artists keep the small logo beside their name.

### Changed

- Band logos get a thin light outline, so a black logo stays visible on the dark page.
- When the page can't connect to the LG TV, the error now gives the reason for both the secure and the plain connection. Before, it only showed the plain one, which newer TVs always refuse, so the real reason was hidden.

## 1.10.0 (14 November 2026)

### Added

- **Band logos.** When the artist has one, their logo shows beside the artist name. It looks on Wikidata first, which usually has the official logo, then on Fanart.tv, which is fan-made and more hit and miss. It needs a free [Fanart.tv API key](https://fanart.tv/get-an-api-key/), entered in the new **Band logos** section of the settings page. Most artists have no logo, and then nothing changes. Each artist is looked up once and remembered in `band_logos.json`.
  - **Show band logos next to the artist name** turns them on or off.
  - **Never show a logo for these artists** is a list of names to skip, for when the only logo on offer is one you don't like.
  - **Clear cached logos** looks them all up again.
- **Wake the TV and open the app when music starts** (LG TVs). When playback starts after a break, the page switches the TV to the now-playing app. With the TV's MAC address filled in, it can also wake a TV that's fully off, using Wake-on-LAN. **Look up the TV's MAC address automatically** fills it in for you. A quick pause and resume is ignored: it only switches when music has been stopped for at least 2 minutes, which you can change under **Only when music has been stopped for at least**, or set to 0 to switch every time. This needs the webOS app from this repository installed on the TV, and **a one-time re-pair**: tick **Pair the TV again**, save, and accept the pop-up on the TV.
- **"On this day" on the idle screen.** If Last.fm is set up, the idle screen alternates between a record to put on and something you scrobbled on this date in a past year, going back up to 20 years.
- **Version number on the page**, small in the bottom-right corner, and **the page now reloads itself after an update**, so the TV no longer keeps the old version open.
- **Diagnostics links** at the bottom of the settings page, for the plain data pages used in troubleshooting. There's a new one for band logos at `/api/logos`, `/api/tv` now shows what happened the last time music started (`last_launch`), and `/api/discogs` lists any records not counted as vinyl.
- **"Playing via Tidal Connect"** (or Spotify Connect) in the strip along the bottom when a Connect app is playing without shuffle.
- **`backup.bat`**, for Windows: saves a dated copy of your settings, with keys, into a Google Drive folder and keeps the newest 20. `deploy.bat` runs it first when the two are in the same folder. Edit the `DEST` line if your Google Drive isn't on `G:`.

### Changed

- **Switch to spinning vinyl when I own it on vinyl** now needs the album itself to be in your collection. Before, it also switched when you owned the track on a different record, such as a compilation.
- The connection to the LG TV is kept open and reused, instead of being opened again for every nudge. This is meant to stop the occasional "connection reset" errors.
- After a failed attempt to load your Discogs collection, the page retries after 10 seconds, then waits longer each time up to 5 minutes, instead of always waiting 5 minutes.
- The webOS app declares `requiredACG` in `appinfo.json`, which LG's packaging tool requires from webOS TV 27 (March 2027).

### Fixed

- **The spinning record stuttering when the track changed.** The new cover is now loaded and decoded before it's shown, and the record label uses a smaller copy of it.
- **Owning the exact album was reported as only owning the track.** An album match now always wins.
- **Box sets left out of the idle screen.** Discogs lists "Box Set" before "Vinyl" for these, and only the first format was checked.
- An album that Last.fm doesn't know no longer counts as a Last.fm error.
- Two parts of the page asking for the TV connection at the same moment could make the TV drop it.

## 1.9.4 (2 October 2026)

### Fixed

- **DSD files now show properly.** The Source line read the rate in the wrong unit (for example "2.8 kHz") and the bit-perfect badge stayed on "Checking..." for ever. It now shows the file type and DSD rate, such as **DSF · DSD128 (5.6 MHz)**, and compares the DSD rate going in with the rate reaching the DAC: **Bit-perfect** when native DSD arrives at the same rate, and **Being resampled** if the rate changes.
- When a DSD file reaches the DAC as ordinary PCM, the badge says **DSD sent as PCM** instead of giving a verdict. It could be DSD wrapped as DoP (fine) or converted to PCM (not), and the two look the same from the page. The Windows script shows the same.

## 1.9.3 (2 October 2026)

### Fixed

- **The "Zen LED should be" colours were wrong for the Zen DAC V2.** iFi's manuals disagree, and the page used the newer one (green up to 96 kHz, yellow above). A real Zen DAC V2 on firmware 7.6b follows the older manual, so the page now defaults to that: **yellow** for 44.1 and 48 kHz, **white** for 88.2 kHz and above, **cyan** for DSD64/128 and **red** for DSD256. Checked on 44.1, 48, 96 and 192 kHz tracks.

### Added

- **Zen LED colours** on the settings page chooses between the older and newer manual, in case your DAC follows the newer one. The Windows script follows the same setting.

## 1.9.2 (2 October 2026)

### Changed

- When a "Connect" service is shuffling, the strip along the bottom now says **Tidal Connect · Shuffle is on** (or Spotify Connect), instead of **Up next · Shuffle is on**. With those services the shuffle belongs to the phone app and there's no "up next" to show. Volumio's own player still says "Up next".

## 1.9.1 (2 October 2026)

### Added

- **File format on the Source line for Tidal Connect**, such as **FLAC · 44.1 kHz / 16-bit**. Volumio reports the codec for Tidal Connect, and the track type for local files. When Volumio plays Tidal itself it reports only the service name ("tidal"), so nothing is added there. Only recognised formats are shown (FLAC, ALAC, WAV, AIFF, MP3, AAC, Ogg Vorbis, Opus, WavPack, APE and DSD). The Windows script shows it too.

### Fixed

- The scrobble message could be partly hidden behind the album cover. It now sits in front.

## 1.9.0 (2 October 2026)

### Added

- **"Scan to buy" QR code** for records you don't own on vinyl: a code under the cover, with the lowest price, that opens the cheapest pressing's Discogs listings on your phone, cheapest first. "Up next" moves along to start under the track details when the code is showing. It's **off by default**: switch it on under **Show a QR code to buy records I don't own** in the Discogs section of the settings page. The page draws the code itself, with no outside service.

## 1.8.3 (2 October 2026)

### Fixed

- **TV screen not turning off on newer LG TVs** (tested on an LG C5): the notification workaround was refused with "401 insufficient permissions", because the page didn't ask the TV for permission to show notifications. It now asks for that, and for screen control. **Re-pair the TV once after updating:** tick **Pair the TV again** on the settings page, save, then accept the pop-up on the TV.
- If the TV refuses a screen command for lack of permission, the error on `/api/tv` now says to re-pair.

## 1.8.2 (27 September 2026)

### Fixed

- **Progress bar falling behind when Volumio repeats a stuck position**, which Tidal Connect sometimes does. 1.8.1 added each report's age to the position, which made every report look new, so the page kept pulling the bar back to the stuck time. The page now checks whether Volumio's own figure has moved before correcting the bar, and still uses the age-corrected figure to place it.

## 1.8.1 (27 September 2026)

### Fixed

- **Progress bar running ahead or behind** since the instant updates in 1.6.0. Volumio announces a new track before resetting its position, so the bar could start well ahead and stay there for up to 30 seconds, then fall a few seconds behind once corrected. The page now asks Volumio again 1.5 and 4 seconds after each track change, and allows for how old each reported position is, so the bar is correct within about 2 seconds of a track change and stays in step.

## 1.8.0 (27 September 2026)

### Added

- **Update notice:** the settings page shows a banner when a newer version is on GitHub, with the main changes and the command to update. It checks GitHub's changelog a minute after starting and every 6 hours, and there's a **Check now** link. Nothing is downloaded or installed automatically.
- **Check GitHub for new versions** on the settings page turns the check off.

## 1.7.0 (27 September 2026)

### Added

- **Stuck-Volumio warning:** the status dot turns amber if Volumio seems stuck, by comparing what Volumio says with what's actually reaching the DAC:
  - Volumio says it's playing, but nothing has reached the DAC for 30 seconds
  - music is reaching the DAC, but Volumio has said it's stopped or paused for 30 seconds
  - the reported track keeps flipping back and forth (three returns within a minute)
  It uses the DAC's running state rather than just whether it's connected, so pausing doesn't trigger it, and it clears by itself once things match again.
- **Restart Volumio** button on the settings page, which restarts the Volumio PC through Volumio's live connection, the same way its own interface does, so there's no need for SSH.

## 1.6.0 (27 September 2026)

### Added

- **Instant updates:** the page now keeps a live connection to Volumio, the same one Volumio's own web interface uses, and Volumio announces every change as it happens. Track changes, pause and play reach the TV within about half a second, instead of up to about 8 seconds.
- Both the older and newer versions of Volumio's live-update protocol (socket.io 2 and 3+) are supported, so a Volumio update is less likely to stop it working.
- If the live connection isn't available, the page falls back to regular checks automatically and keeps trying to reconnect. The status dot shows "Live updates off: checking every few seconds" if it has been off for more than 2 minutes.
- The settings page's status table shows whether live updates are on, and `/api/live` shows more detail.

### Changed

- With live updates on, Volumio is only checked every 30 seconds as a backstop, and pages only check every 10 seconds, so there are far fewer requests.

## 1.5.1 (27 September 2026)

### Fixed

- **TV screen-off on newer LG TVs** (such as the 2025 C5), which refuse the screen commands when asked directly ("404 no such service or method"). The page now also sends them through a blank on-screen notification that's opened and closed at once, the workaround used by other LG remote tools, and remembers whichever method works. You may see a brief flicker as the screen switches off or on.
- `/api/tv` shows which method switched the screen (`screen_method`).

## 1.5.0 (27 September 2026)

### Added

- **Settings backup and restore**, in a new **Backup** section of the settings page:
  - **Download settings with keys:** everything, including your Discogs token, Last.fm key, secret and connection, and TV pairing, so a restore needs nothing re-entered. Keep this file private.
  - **Download without keys:** your settings only, safe to share.
  - **Restore from a backup file:** choose the file and click **Restore**. Restoring a backup made without keys keeps the keys that are already saved.
- Settings backup files (`nowplaying-settings-*.json`) are kept out of the repository by `.gitignore`, and the automatic check fails if one is uploaded.

## 1.4.0 (27 September 2026)

### Added

- **Turn the TV screen off when idle** (LG webOS TVs): after 15 minutes with nothing playing, the page switches the TV's screen off. The TV itself stays on, and the picture comes back as soon as music plays. It only happens while the TV is showing the page, so it never turns the screen off while you're watching something else. Set the time, or 0 for never, under **Turn the TV screen off after** on the settings page. The keep-alive doesn't nudge the TV while the screen is off.

### Changed

- The page now asks the TV for permission to control its screen, as well as remote input. **The TV will ask for permission again** the first time: accept it with the remote. If it doesn't ask, tick **Pair the TV again** on the settings page.

## 1.3.7 (27 September 2026)

### Removed

- The file format on the Source line, added in 1.3.6. Volumio reports the service ("tidal") rather than the actual file format for Tidal, so it couldn't be shown reliably. The Source line shows the quality only, as before.

## 1.3.6 (27 September 2026)

### Added

- **File format on the Source line**, such as **FLAC · 192 kHz / 24-bit**, when Volumio reports a recognised format (FLAC, ALAC, WAV, AIFF, MP3, AAC, Ogg Vorbis, Opus, WavPack, APE or DSD). When Volumio doesn't know the format, as it may not with Tidal Connect, the line stays as before. The Windows script shows it too.

## 1.3.5 (27 September 2026)

### Changed

- **Far fewer requests to Volumio:** one shared background check now asks Volumio what's playing every 3 seconds, and the pages, the scrobbler, the scrobble watcher and the Windows script all use that. Before, each asked separately, up to about 51 times a minute with the TV and a laptop open; now it's about 20, however many screens are open.
- **Smoother on TV browsers:** the page only recalculates its layout and rebuilds "Up next" when something has actually changed, rather than on every update.
- `/api/scrobble` shows how many requests have been made to Volumio since the page started.
- If the Volumio PC's clock jumps backwards (for example when it syncs the time after starting up), the page asks Volumio again rather than keeping old details.

## 1.3.4 (27 September 2026)

### Added

- **"Source unconfirmed"** (amber) replaces "Being resampled" when Volumio reports a track as CD quality (44.1 kHz / 16-bit) but the DAC is receiving more. Volumio sometimes misreports hi-res tracks this way, and CD quality can't become hi-res without resampling, so the source figure is the one that's wrong. Any other mismatch, such as the DAC receiving less than the source, still shows "Being resampled". The Windows script shows the same.

## 1.3.3 (27 September 2026)

### Changed

- **Much lighter on Volumio with long playlists:** "Up next" now fetches Volumio's queue only when the track changes, and every 2 minutes in case the queue was edited, instead of on every page update (every 5 seconds). Long queues can make Volumio sluggish, which can cause lagging track details and delayed scrobbles.

## 1.3.2 (27 September 2026)

### Removed

- The **Full-screen cover** style. If it was selected, the page uses **Normal** instead.

## 1.3.1 (27 September 2026)

### Fixed

- The full-screen cover showed as a black screen, because the hidden keep-awake video was drawn on top of it.

## 1.3.0 (27 September 2026)

### Added

- **Six more cover styles** under **Cover style**:
  - **Duotone:** the cover in two tones of its own main colour
  - **Black and white,** with a light film grain
  - **Halftone:** the cover made of coloured dots, sized by brightness, like printed artwork
  - **CD:** the cover printed on a silver disc, which spins while music plays
  - **Cassette:** the cover as the tape's label, with reels that turn while music plays
  - **Full-screen cover:** the cover fills the whole screen, slowly panning, with the details on a darkened side
- **Gaps between pixels (mosaic look)** for pixel art.

### Changed

- Pixel art is now drawn block by block at full size, so the edges are sharp on every browser, including TVs that smooth scaled images.
- **Pixel size** is now **Pixel and dot size**, and also sets the number of dots across for halftone.

## 1.2.0 (27 September 2026)

### Added

- **Cover styles**, chosen under **Cover style** on the settings page:
  - **Normal:** the album cover as before
  - **Pixel art:** the cover drawn as large square blocks, with the size set under **Pixel size** (8 to 96 blocks across, default 32)
  - **Spinning vinyl:** the cover becomes the centre label of a record that spins at 33⅓ rpm while music plays, and stops when paused
- **Switch to spinning vinyl when I own it on vinyl** (on by default): uses your Discogs collection to show the record whenever the track or album is one you own, whatever the chosen style. The idle screen's suggested record also shows as vinyl, not spinning.

## 1.1.2 (27 September 2026)

### Changed

- The scrobble message now stays on screen for 8 seconds by default instead of 4, so it's easier to notice on a TV.

### Added

- **Scrobble message settings** on the settings page: how long the message shows, from 1 to 60 seconds (0 turns it off), and an option to keep it up until the next track starts.

## 1.1.1 (27 September 2026)

### Fixed

- The scrobble message now appears in the top-left corner, above the album art, so it can't overlap a long track title. The status dot hides while it's showing.
- The scrobble message fades out by itself, even on TV browsers that don't run its timer.
- The same track is never announced twice within 10 minutes, if Volumio briefly re-sends its details.

## 1.1.0 (27 September 2026)

### Added

- **Scrobble confirmations:** a message in the top-right corner, such as "Scrobbled by Tidal: Farewell Transmission", once Last.fm has recorded a scrobble. It works for Tidal Connect (scrobbled by the Tidal app) and Volumio's own playback (scrobbled by this page), by checking your Last.fm recent tracks every 30 seconds while music plays.
- **Missed-scrobble warning:** the status dot turns amber if three tracks in a row, each played past halfway, never reach Last.fm, for example if Tidal's Last.fm connection has dropped. Skipped tracks don't count.
- `/api/scrobble` now also shows the confirmation details.

## 1.0.0 (27 September 2026)

The first versioned release.

### Now-playing TV page

- Full-screen now-playing page served by the Volumio device, for a TV or any browser
- Album art with a blurred, slowly moving background, and accent colours taken from the cover
- Progress bar with elapsed time and track length, matching the Tidal app
- Source and DAC formats, with a bit-perfect badge and an 8-second "Checking..." grace period at the start of each track
- Expected iFi Zen DAC V2 LED colour, with the firmware version and variant detected automatically from USB
- Discogs: "Owned on vinyl" with pressing, date added and current value, or "Not owned on vinyl" with the lowest price to buy
- Last.fm: play counts, loved tracks, and when you first scrobbled and last played each track
- Last.fm scrobbling for everything Volumio plays, skipping Tidal Connect and other "Connect" services
- Up next from Volumio's queue, with the details column resized so it never overlaps
- Idle screen suggesting a random record from your vinyl collection when nothing has played for 2 minutes
- Status dot that turns amber when Discogs, Last.fm, scrobbling or the TV keep-alive needs attention
- LG TV keep-alive that stops the webOS screen-saver, using a pointer nudge or a remote colour button
- Tab icon and title showing the current album cover, track and artist
- Settings page at `/settings`, with a status summary
- One-line installer, `install.sh`, that also handles updates
- Last.fm connection stored separately in `lastfm_session.json`, so replacing `config.json` can't disconnect scrobbling

### Windows terminal check

- `check-volumio.bat` reads everything from the TV page, so it needs no SSH, PuTTY or password
- Real album art in Windows Terminal using Sixel, or coloured block art elsewhere
- Shows the source and DAC formats, bit-perfect status, Zen LED colour, and Discogs and Last.fm details
