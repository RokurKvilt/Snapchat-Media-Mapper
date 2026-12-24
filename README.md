# Snapchat-Media-Mapper

## About

This project fixes one of the biggest problems with Snapchat’s data export. Snapchat doesn’t reliably link media files to their corresponding messages, so this script reconnects them automatically.

**Quick start** · [Get your ZIPs](#getting-your-snapchat-data) · [Install](#installation) · [Run the mapper](#usage) · [Find a photo](#media-matching)

## Why I built this

I wanted an easy way to go back years in a Snapchat conversation and see the photos, videos and messages we’d sent each other. In chats where we’d shared thousands of photos and videos, finding one by scrolling was practically impossible.

I figured I could just download my Snapchat data and browse it myself. Then I realized I had a folder full of media and no reliable way to tell which message each file belonged to. Snapchat’s `Media IDs` only helped me match a small fraction of the files.

## Challenges

I could match almost every video using the timestamp stored inside it. With photos and overlays, I couldn’t find anything in the files that told me when they were created.

I spent a long time trying to figure out if I could decode the media IDs or if I’d missed some hidden metadata in the images. Neither approach got me anywhere.

Then I found a timestamp I’d been missing. It was in the ZIP archive itself. By the time I’d unzipped the files, the timestamp I needed was gone.

## How it works

The ZIP keeps a timestamp for each file, even when the photo or overlay itself has no date. In my export, **all 2,342 eligible media files shared the same UTC second with at least one message**.

The script reads each file’s last-modified time from the ZIP’s extended timestamp field (`0x5455`) and restores it when extracting the file. It then converts that time to milliseconds to compare it with the messages in `chat_history.json` and `snap_history.json`. Snapchat calls the field `Created(microseconds)`, but the values in my export are in milliseconds.

The script looks for the closest message within 30 seconds. For each attachment a message already has, it adds five seconds to that message’s score. This gives other messages sent around the same time a chance to match.

It saves the filename in the message’s `matched_media` array. If a photo or video has a matching overlay from the same second, it saves both filenames together.

## Getting your Snapchat data

1. Sign in at [accounts.snapchat.com](https://accounts.snapchat.com/) and open **My Data**.
2. Include **Saved Chat History**, **Snap History** and any available chat media. Choose JSON if you’re offered a format choice. You can include **Memories** too.
3. Choose a date range, or turn the date filter off for all available data. Confirm your email and submit the request.
4. When the export is ready, download **every ZIP from that request**. Leave the files zipped so the mapper can read their timestamps.

[Snapchat’s download guide](https://help.snapchat.com/hc/en-us/articles/7012305371156-How-do-I-download-my-data-from-Snapchat) explains where to find your exports and what data may still be available.

## Installation

You’ll need Python 3.9 or newer. Open a terminal in the folder containing `splitter.py`. On macOS or Linux, run the following commands to create a virtual environment and install `tqdm`, the only dependency.

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements.txt
mkdir -p input
```

## Usage

Put the ZIPs from **one export** in `input/`, including any numbered parts. Run this from the project folder with the virtual environment active.

```sh
python splitter.py
```

The script runs locally. The report shows how many eligible media files were matched. Overlays, thumbnails and other files count toward the folder total but stay outside the match percentage. A 100% match rate means every candidate found a message. It doesn’t guarantee every pairing is correct.

Keep your ZIPs and `output/` private. They can contain messages, photos, account details and location history.

**Running it again?** With both histories and the chat media folder already present, the script adds missing JSON files and can fill an empty or missing Memories folder. It leaves existing matches alone. To rebuild them, move `output/` somewhere safe before running again.

## Output structure

| Folder | What you’ll find |
| --- | --- |
| `output/json/` | The updated `chat_history.json` and `snap_history.json`, plus the other exported JSON files copied unchanged. |
| `output/chat_media/` | All chat media in one folder, including overlays, thumbnails and unmatched files. |
| `output/memories/` | Memories files, if included in the ZIPs. These stay separate from chat attachments. |

## Media matching

Open either history in `output/json/` and search for `matched_media`. Here’s what that field looks like for a photo with a separate overlay.

```json
{
  "matched_media": [
    {
      "filename": "2025-01-01_media~beach.jpg",
      "overlay": "2025-01-01_overlay~caption.png"
    }
  ]
}
```

Open `output/chat_media/2025-01-01_media~beach.jpg` to see the photo. The optional overlay sits beside it.

Each history keeps its conversation keys and message order. The script removes `Media IDs` where present and adds `matched_media` to every record. A message can have several attachments. An empty array means the mapper found no match.

## Accuracy and limitations

In my export, I haven’t found any orphaned media. Every file eligible for matching appears to be attached to the right message. I need to do more research to confirm this, especially for messages sent close together.

For 563 files, more than one message fell in the same second. Run `python check_timestamps.py` to measure the time gaps and see how often the mapper picked the nearest message. The checker also shifts timestamps by 60 seconds in memory as a control test. The mapper always uses the original timestamps.

## Future plans

I’d like to build an archive viewer so you can jump back to an old conversation and see the photos and videos alongside the messages you sent and received, without scrolling through years of chat.
