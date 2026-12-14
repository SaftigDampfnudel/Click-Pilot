# ClickPilot website

This is a static website. It can be hosted on GitHub Pages or any static website host.

## Publish with GitHub Pages
1. Create a GitHub repository and upload the **contents** of the `website` folder to its root (including `downloads/ClickPilot-Source.zip`).
2. In the repository, open **Settings → Pages**.
3. Under build/deployment, select **Deploy from a branch**, choose `main` and `/ (root)`, then save.
4. Wait for GitHub Pages to publish the page. The URL appears in Settings → Pages.

The download button currently downloads the source ZIP. There is no compiled `.exe` in this package yet. Build and test the Windows app before advertising it as a ready-to-run download.

## Windows installer

Build `ClickPilot-Setup.exe` with `desktop/build_installer.bat` (or the GitHub workflow) and copy it to `website/downloads/ClickPilot-Setup.exe`. The download button on the page points to that file.
