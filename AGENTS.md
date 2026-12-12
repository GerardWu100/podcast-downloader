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

## Current priorities

- Download correctness and failure visibility.
- Keeping up with YouTube countermeasures (player clients, PO tokens,
  cookies) with the least possible manual intervention.
- Detect silent failures such as an expired login or a download that stops
  producing files.
- Improve listening quality. The pipeline already carries chapter markers
  through `--add-metadata`.

This is a personal library distributed through Audiobookshelf. Evaluate new
features and sources by their benefit to listeners and maintenance cost.
Start with yt-dlp. For example, `media/rumble.py` reads Rumble's channel
tabs directly because the standard extractor mixes videos and live streams.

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
