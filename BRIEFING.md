# WP-Mirror — Shared Briefing (read first)

Mission: build a modern successor to WinPhoneProjection (2014). Goals in priority order:
1. Seamless device detection (phone plugged in → mirror appears)
2. Screenshot capture
3. Screen recording
4. Device control (touch/input injection) — hardest, stretch
5. Stretch: expose control as an MCP server so AI agents (Hermes/Claude) can see + drive the phone, à la mobile-mcp / Argent

## Ground truth about THIS machine
- Host: Windows 10. Terminal is bash (MSYS/git-bash): POSIX syntax, `/c/Users/Chinmay/...` paths work for bash builtins; pass `C:/Users/...` forward-slash paths to native tools.
- Python 3.11 (`python`), Node v22.23.2, npm 12, git 2.54, uv installed. NO `python3`.
- **No Visual Studio / MSBuild detected** (checked standard Program Files paths). Before choosing a compile-dependent stack, verify with:
  - `"C:/Program Files (x86)/Microsoft Visual Studio/Installer/vswhere.exe" -all -products '*'`
  - `dotnet --version`, `rustc --version`, `gcc --version`
  - A VS2015 community ISO exists at `C:/Users/Chinmay/Downloads/wp-dev-setup/vs2015.3.com_enu.iso` as last-resort offline installer.

## Ground truth about the old rig (PROVEN WORKING)
- `C:/Users/Chinmay/Downloads/WinPhoneProjection/` contains the working binaries:
  - `MyProjectionClient.exe` (109 KB), `WP81ProjectionClient.dll` (93 KB), `WP81ProjectionClient.lib`
  - VERIFIED previously: projects the connected Lumia 1020 over USB at ~30 fps. Desktop shortcut: `MyProjectionClient.lnk`.
  - These are x86-era binaries from 2014 — treat as fragile; wrapping them is legitimate for v0.
- Full source (reverse-engineered VC++ project of Microsoft's "Project My Screen App" 8.10.12349 protocol):
  `C:/Users/Chinmay/wp-mirror/reference/WinPhoneProjection/` — READ ONLY, never modify.
- Target device: Lumia 1020 (RM-875), Windows Phone 8.1, dev-unlocked AND interop-unlocked.
  Projection is enabled on the phone via Settings → project my screen (tap to enable USB projection).
  Interop unlock matters: it may enable privileged input-injection routes later.

## Workspace ownership (do not cross)
- `research/` — researcher agent only
- `app/` — scaffolder agent only (log decisions in `app/NOTES.md`)
- `reference/` — read-only clone
- Root `PLAN.md` — researcher writes it; scaffolder may read it, never write it

## Today's bar
Smallest WORKING increment beats complete-but-broken. Every claim of success must be backed by a
real command output, file, or screenshot path. If blocked (e.g. no compiler), document the exact
unblock step instead of faking progress.
