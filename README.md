---
title: FluxDL 3D Transfer Studio
emoji: ⚡
colorFrom: blue
colorTo: indigo
sdk: docker
app_port: 7860
pinned: false
---

# FluxDL 3D Cross-Platform Web Studio (`fluxdl.dpdns.org`)

Premium 3D animated web studio running the full **FluxDL** engine across **Android, iPhone/iOS Safari (PWA), and Desktop PC**:

- **Direct Accelerated Downloader** (Google Drive unwrap + up to 64x server-side curl sockets + paused/resumed browser Range downloads)
- **YouTube Video & Direct Song Search** (MP4 up to 1080p & MP3 64–320kbps)
- **Instagram Reel/Post Downloader** (MP4 & MP3)
- **Pinterest Video Pin & `pin.it` Downloader** (MP4 & MP3)
- **Smart Mood ID3 Tagging & Organized Folder Vault ZIP** (`Videos/`, `Songs/Sad Songs/`, `Songs/DJ Songs/`, `Songs/Normal Songs/`)
- **Interactive 3D WebGL2 Reactor + Low-RAM Battery Toggle**

## Hugging Face + Custom Domain (`fluxdl.dpdns.org`) Setup
1. Create a new **Docker Space** on Hugging Face (`huggingface.co/new-space`) and upload all files from this folder.
2. Copy your Space direct host (e.g. `yourusername-fluxdl.hf.space`).
3. Paste `cloudflare-worker.js` into Cloudflare **Workers & Pages**, replace `HF_SPACE_HOST`, deploy, and bind **Custom Domain** `fluxdl.dpdns.org`.
