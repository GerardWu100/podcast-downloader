# Podcast Downloader: Goal and Intent

This file sets the goal for every AI session in this repository. Judge all
suggestions, features, and refactors against the goal below. If work does not
serve it, say so instead of recommending it.

## Ultimate goal

Reliably turn selected online video sources (mostly YouTube channels and
playlists) into a clean, sponsor-free MP3 podcast library in Audiobookshelf,
self-hosted, with as little ongoing manual attention as possible.

The two words that matter most are "reliably" and "little attention". The
purpose of this project is listening to podcasts, not maintaining a
downloader. Work that makes the system more trustworthy or lower-touch serves
the goal; work that adds surface area without doing either does not.

## What "done" means

The build phase is complete. The pipeline, web UI, JSON API, browser
extensions, and Docker deployment all work and are tested. Remaining work is
operational: the system should be able to tell its operator when it has
quietly stopped working (heartbeat or digest notifications, cookie freshness,
detection of YouTube 403/PO-token breakage) rather than gain new features.

## In scope

- Download correctness and failure visibility.
- Keeping up with YouTube countermeasures (player clients, PO tokens,
  cookies) with the least possible manual intervention.
- Small listening-quality improvements that ride the existing pipeline.
  Chapter markers already ride along through `--add-metadata`.

## Out of scope

- Multi-user or multi-tenant operation. This is a personal tool; the three
  accounts that exist are enough.
- Transcripts, search, or research features.
- A public RSS feed. Audiobookshelf already handles distribution.
- Support for sites yt-dlp does not already handle incidentally. The one
  exception is Rumble channel tabs (videos or lives), which the owner asked
  for and `media/rumble.py` reads from Rumble's own page JSON.

## Standing invariants

- Success is defined by the filesystem, never by a subprocess exit code: an
  MP3 must appear or change in the active source folder.
- The MP3 `date` and `comment` tags are the retention database. Nothing may
  rewrite MP3 metadata without preserving both tags, or retention breaks.
  Tagging must finish in the scratch folder, replacing the untagged file with
  one atomic rename, before the MP3 moves into the library, so Audiobookshelf
  never indexes an untagged or partial file.
- One host, one instance. State files use advisory locks that assume a local
  filesystem; never run replicas or mount the data directory over a network
  filesystem.
- Queue and archive state changes only after verification, tagging, and
  publication all succeed, in that order. The one exception is the drop rule:
  after `max_download_attempts` failures that blame the video itself, a direct
  URL leaves the queue. Block and network failures never count toward it.

## Public project: privacy

Strangers can see this project: its published output, and for public repositories every file and commit. Never write the owner's email, local paths (such as `/Users/<user>`), account numbers or IDs, holdings or trades, names, code or data from private repositories, server addresses, or other people's details. This also applies to anything copied in from other projects. The owner's name is allowed only where it is already public, such as the website byline. When unsure, leave it out and ask.
