# Changelog

## Unreleased

- Proton patch actions refuse a missing or relative Steam library path before the installer starts. The prefix is `<library>/steamapps/compatdata/<app id>`. A successful apply records `proton_action_ran` in `.patch_applied.json`.
- Docs now cover the full `.backup` copy inside the install, content directories named `save` or `saves`, Proton writes outside the install, leftover `.vnpm-stage-*` directories, `vnpm.log`, `config.json` mode `0600`, and `~/.local/share/vnpm/bin`.
