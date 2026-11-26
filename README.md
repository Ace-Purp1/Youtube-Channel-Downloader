# Channel Downloader

A simple Windows app for browsing a creator's channel and downloading their videos.

## Features

- Load any channel by link or `@handle` (Videos, Shorts or Live streams)
- Tick boxes, shift-click to tick a range, or tick everything at once
- Download size for each video, plus a running total of what you've ticked
- Download ticked videos or everything in the list
- Quality options: best, 1080p, 720p, 480p, or MP3 audio, plus optional subtitles and thumbnails
- Search, sort, thumbnail preview, light and dark themes
- Remembers what you've already downloaded, so re-running only grabs new uploads

## Download

Get **ChannelDownloader.exe** from the [latest release](../../releases/latest).

For full quality (1080p and above) and MP3, install ffmpeg and Deno once:

```
winget install Gyan.FFmpeg
winget install DenoLand.Deno
```

Windows may show "Windows protected your PC" the first time you run the app. Click **More info**, then **Run anyway**. This happens because the app isn't code-signed.

## Run from source

1. Run `setup.bat`. It installs Python, the required packages, ffmpeg and Deno.
2. Run `run.bat` to start the app, or `build_exe.bat` to build `dist\ChannelDownloader.exe`.

If downloads stop working, run `update.bat` to update yt-dlp.

## Credits

Built on [yt-dlp](https://github.com/yt-dlp/yt-dlp) and [Sun Valley ttk theme](https://github.com/rdbende/Sun-Valley-ttk-theme).

## Disclaimer

Only download videos you have the right to: your own, Creative Commons videos, or videos you have the creator's permission to download. Respect YouTube's Terms of Service and copyright law. This project isn't affiliated with or endorsed by YouTube or Google.
