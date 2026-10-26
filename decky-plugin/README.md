# VN Patch Manager for Steam Deck

Apply visual novel patches from the SteamOS Game Mode Quick Access menu.

## Install

1. Install [Decky Loader](https://github.com/SteamDeckHomebrew/decky-loader).
2. Install this plugin from its zip in Decky's settings.
3. Open the Quick Access menu, install VN Patch Manager if it asks, and choose the folder that holds your patches.

The plugin starts the patch manager. You do not need Konsole, pip, or a frontend build on the Deck.

The menu installer downloads GitHub `main`. The panel lists the catalog the daemon returns. Restore asks before it changes the game. Restart a daemon that was already running after you install or update. Zip and 7z patches both work after 7-Zip is installed.

Updating this plugin zip does not update `~/.local/share/vnpm`. Closing Quick Access does not stop the daemon.
