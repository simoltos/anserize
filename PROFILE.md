# Profile reference

Anser reads one profile for the system and one for each participating desktop account. The dictionary defaults correspond to Omarchy 4.5.0 on x86_64.

| Scope | Active file | Apply command |
| --- | --- | --- |
| System | `/etc/anser/profile.asr` | `sudo anser apply --system` |
| User | `~/.config/anser/profile.asr` | `anser apply --user` |

For example, put the package selection in the system profile.

```text
apps.ghostty.enable = true;
packages.install = ["cjson"];
```

Put the terminal preference in the personal profile.

```text
apps {
  ghostty {
    font_size_pt = 14;
  }
}
```

The dotted form `apps.ghostty.font_size_pt = 14;` has the same meaning. Validate files from the checkout with these commands.

```sh
./anser check --system root.profile.asr
./anser check --user user.profile.asr
```

Anser reports an option in the wrong scope with its file, line, and correct profile name. The commands `check`, `diff`, and `apply` also accept an ASR path after the scope option. An explicit path supplies the settings for that invocation. The `install` command writes to the active system profile.

## Syntax and defaults

- Assign each key once. End each assignment with `;`. Blocks can contain other blocks and dotted keys.
- Use `true` or `false` for a boolean. Write an integer in decimal notation.
- Put double quotes around strings. Strings accept JSON escape sequences.
- Put a list of strings in square brackets. Separate the strings with commas. Each string in a list must be unique.
- Start a comment with `#`. The comment ends at the end of the line.

Run `./anser defaults` to print the dictionary values for both scopes. Applying a profile checks the actual configuration. Removing a preference restores its managed default on the next apply. For example, removing the Ghostty size setting selects 9 points, including after a manual edit.

An account without a personal profile starts with Omarchy's defaults. Removing a previously applied personal profile restores its managed defaults on the next user apply. A privileged full apply discovers the local desktop accounts automatically.

## System packages and application roles

`packages.install` takes the names of explicitly requested repository packages. Its default is an empty list. Use lowercase ASCII letters, digits, or `@._+-`. A package name can have up to 255 bytes and cannot start with a period or hyphen.

Anser resolves dependencies through libalpm. Only explicit requests enter the profile. Removing a list entry retains a package that was already installed when Anser adopted it. Anser requests removal of packages it installed when the profile releases them. The transaction must satisfy the dependencies of the remaining packages.

`apps.NAME.enable` controls the presence of a known application. `apps.qemu.enable` selects `qemu-desktop`. `apps.voxtype.enable` selects `voxtype-bin`. Model selection is a separate setting. Folio follows the same repository and signature policy as other applications.

`apps.NAME.default` takes the complete list of roles for that application. A dash in the table means the application has no role setting.

| Application | `enable` default | `default` in the original image | Accepted roles |
| --- | --- | --- | --- |
| `chromium` | `true` | `["browser"]` | `browser`, `pdf` |
| `evince` | `true` | `["pdf"]` | `pdf` |
| `firefox` | `false` | `[]` | `browser`, `pdf` |
| `folio` | `false` | `[]` | `file_manager` |
| `foot` | `true` | `["terminal"]` | `terminal` |
| `ghostty` | `false` | `[]` | `terminal` |
| `google_chrome` | Follows the Omarchy release | `[]` | `browser`, `pdf` |
| `moonlight` | `true` | — | — |
| `nautilus` | `true` | `["file_manager"]` | `file_manager` |
| `neovim` | `true` | `["editor"]` | `editor`, `markdown` |
| `obsidian` | `true` | `["markdown"]` | `markdown` |
| `papers` | `true` | `[]` | `pdf` |
| `qemu` | `false` | — | — |
| `readest` | `false` | `[]` | `pdf`, `epub` |
| `superwhisper` | `true` | — | — |
| `voxtype` | `false` | — | — |

The `browser` role handles HTTP links, HTTPS links, and HTML files. The `terminal` and `editor` roles set the applications Omarchy starts for those tasks. The `file_manager` role opens directories. The `pdf`, `epub`, and `markdown` roles set the default applications for those file types.

Assign a role to one application in the personal profile. An explicit assignment takes priority over an inherited role. An empty list releases all roles for that application. Disabling an application releases its inherited roles. Folio and Nautilus use the same file manager service. To enable Folio, set `apps.nautilus.enable = false;` in the same profile.

Enable Firefox in the system profile. Set `apps.chromium.enable = false;` and `apps.google_chrome.enable = false;` there to exclude both browser packages. Set Firefox's roles in the personal profile.

```text
apps.firefox.default = ["browser", "pdf"];
```

### Application settings

| Key | Profile | Accepted values | Omarchy default | Effect |
| --- | --- | --- | --- | --- |
| `apps.ghostty.font_size_pt` | User | Integer from `1` to `2147483647` | `9` | Set the font size in points. |
| `apps.neovim.omarchy` | System | Boolean | `true` | Select Omarchy's Neovim configuration. Set `false` for stock Neovim. |
| `apps.neovim.cmdline` | User | `"popup"`, `"bottom"` | `"popup"` | Position the command line in the Omarchy Neovim configuration. Stock Neovim uses the bottom line. |
| `apps.neovim.completion` | User | `"automatic"`, `"manual"` | `"automatic"` | In Omarchy Neovim, select `"manual"` to show completions only on request. Press **Ctrl + Space** to open the completion menu. |
| `apps.firefox.exclude_schemes` | System | `[]`, `["mailto"]` | `[]` | Remove Firefox as a handler for these URL schemes. |
| `apps.firefox.addons` | User | List of sources | `[]` | Select extensions for the account's default Firefox profile. |
| `apps.firefox.profiles.NAME.addons` | User | List of sources | `[]` | Select extensions for the named Firefox profile. |
| `apps.starship.compact` | User | Boolean | `false` | Select the compact Starship prompt. |
| `apps.voxtype.choose_model` | System | Boolean | `false` | Show the model choices when setting up Voxtype. |

### Firefox extensions

Use the name shown in `about:profiles`. Put names with spaces or periods in double quotes. This example selects six extensions for the default profile and Copy URL for `lavoro`.

```text
apps.firefox {
  addons = ["local:copy-url", "local:yt-dlp", "local:whatsapp-slim", "amo:omafox", "amo:ublock-origin", "amo:darkreader"];
  profiles.lavoro.addons = ["local:copy-url"];
}
```

Anser combines lists that refer to the same Firefox profile.

- `local:` selects one of the three signed XPI files shown above. Put `copy-url.xpi`, `yt-dlp.xpi`, and `whatsapp-slim.xpi` in `.local/firefox-addons/` before installation or ISO preparation. The runtime includes each available file under `/usr/share/anser/firefox-addons/` with its license notice.
- `amo:` selects a public extension using its Mozilla Add-ons URL slug. Anser checks the release hash and caches the XPI. Firefox verifies the Mozilla signature during installation. Omafox also uses a native messaging host and a theme hook. Anser can build its host from verified upstream source in the user's data directory.

Run `anser diff --user` to inspect extension changes. Close the affected Firefox profile before applying them. Create a missing named profile in Firefox, then apply again. Anser removes extensions that it installed when their entries are removed. It preserves extensions installed independently.

## Web apps

Set `webapps.NAME.enable` in the system profile. Its default is `true`. A value of `false` removes the launcher and filters the Omarchy shortcuts for that site.

| Group | Supported names |
| --- | --- |
| Google sites | `google_contacts`, `google_maps`, `google_messages`, `google_photos` |
| Other sites | `basecamp`, `discord`, `grok`, `hey`, `zoom` |

HEY handles `mailto` in the original image. Set `webapps.hey.enable = false;` to release this association. An existing user can keep a personal mail application.

## Desktop, menus, and agents

| Key | Profile | Accepted values | Omarchy default | Effect |
| --- | --- | --- | --- | --- |
| `desktop.workspace` | User | `"dwindle"`, `"scrolling"`, `"floating"` | `"dwindle"` | Set the default workspace layout. |
| `desktop.stay_awake.mode` | User | `"omarchy"`, `"system"` | `"omarchy"` | Select what the Stay Awake control does. |
| `desktop.workspaces.dynamic` | User | Boolean | `true` | Permit a swipe beyond the last workspace to create another workspace. |
| `desktop.touchpad.natural_scroll` | User | Boolean | `false` | Change the direction of two-finger scrolling. |
| `desktop.touchpad.workspace_swipe` | User | Boolean | `false` | Switch workspaces with a horizontal three-finger swipe. |
| `desktop.icons.provider` | System | Boolean | `false` | Supply the desktop icon component on compatible Omarchy releases. |
| `desktop.icons.enable` | User | Boolean | `false` | Show desktop icons on floating workspaces when the provider is available. |
| `desktop.icons.size` | User | `32`, `40`, `56` | `40` | Set the icon size in logical pixels. |
| `desktop.icons.spacing` | User | `4`, `8`, `16` | `8` | Set the spacing between desktop items in logical pixels. |
| `desktop.icon_set` | User | `"original"`, `"papercraft"`, `"arcade"` | `"original"` on 4.5, `"papercraft"` on 4.6 | Select the app icons in the launcher and dock. |
| `bar.workspaces.style` | User | `"numbers"`, `"dots"` | `"numbers"` | Select the workspace widget on the Omarchy bar. |
| `bar.system_menu.enable` | User | Boolean | `false` | Put a button for the System menu at the right end of the bar. |
| `bar.passwordless_sudo.shortcut` | User | Boolean | `false` | Show the inactive passwordless sudo indicator on hover. Click to open Omarchy's duration chooser. |
| `desktop.branding` | System | `"omarchy"`, `"anser"` | `"omarchy"` | Select the artwork and names on the installed system. |
| `dock.pins` | User | List of desktop entry IDs | `["org.gnome.Nautilus", "chromium", "foot", "omacalc", "omawrite", "X", "YouTube"]` | Set the dock order. Omit the `.desktop` suffix. |
| `menu.terminals` | User | Selection from the defaults | `["alacritty", "foot", "ghostty", "kitty"]` | Set the terminal choices in Omarchy menus. |
| `menu.browsers` | User | Selection from the defaults | `["chromium", "chrome", "brave", "brave-origin", "edge", "firefox", "zen"]` | Set the browser choices. |
| `menu.dictation` | User | Selection from the defaults | `["superwhisper", "voxtype"]` | Choose which installers to show. An empty list hides the dictation submenu. |
| `dictation.default` | User | `"superwhisper"`, `"voxtype"`, `"cohere-asr"`, `"none"` | `"superwhisper"` | Select the account's dictation application. Use `"none"` to clear the selection. |
| `dictation.language` | User | `"auto"` or a supported language code | `"auto"` | Select the spoken language for Cohere. |
| `dictation.stream` | User | Boolean | `false` | Insert confirmed words as you speak. |
| `dictation.cohere_asr.executable` | User | File path | Required for Cohere | Locate the compiled microphone client. |
| `dictation.cohere_asr.model` | User | Directory path | Required for Cohere | Locate the tokenizer and model weights. |
| `agents.exclude` | System | List containing `"grok"` or `"grokbot"` | `[]` | Remove those providers from the agent menu and panel. |
| `agents.login_feedback` | System | Boolean | `false` | Show installation progress and the sign-in link in the agent panel. |
| `agents.NAME.show_in_panel` | System | Boolean | `true` | Show the provider in the top bar agent panel. |
| `agents.NAME.default` | User | Boolean | `false` | Select the account's default agent. |
| `agents.NAME.install` | User | Boolean | `false` | Install the agent for the account if the executable is missing. |

Set `desktop.icons.provider = true;` in the system profile to enable the desktop icon component. Anser supports Omarchy 4.5.0 and uses the same integration for compatible 4.6 patch releases. It validates the integration against the installed files. On a system with native support, Anser uses the installed component. Personal settings control visibility and layout. The shell opens files with their default applications and supports transfers between the desktop and Folio.

With the `"dots"` style, each monitor shows its occupied workspaces and its active workspace. Click the hollow dot to open a new workspace on that monitor. The dot is available when the monitor has a free workspace slot. Click the active indicator to cycle through workspace layouts.

The System menu button opens the same menu as **Super + Escape**. Use that menu to select shutdown, restart, or another system action.

With the passwordless sudo shortcut enabled, Omarchy handles the duration, authentication and expiry.
Click the active indicator to revoke the grant. Omit the option or set it to `false` to use Omarchy's default indicator.

Set `desktop.stay_awake.mode = "system";` to keep background work running with the lid closed.
Use **Stay Awake** in the Toggle menu, the cup in the bar, or **Super + Ctrl + I**.
The screen can still lock. The user service holds the system sleep and lid inhibitors until you turn it off or log out.
Applying the profile selects the control. You decide when to turn it on.

Use `anser stay-awake on` to start the service or `anser stay-awake on 2h` to select a duration.
Use `s`, `m`, `h`, or `d` for seconds, minutes, hours, or days. A number alone means seconds.
You can change the duration while the service runs. The menu also has a **Stay Awake for…** entry.
Use `anser stay-awake status` to check the current state and `anser stay-awake off` to release the inhibitors.

Set `desktop.icon_set = "anser-classic";` to use the colored Omarchy 4.5 artwork on 4.6. Set `desktop.icon_set = "original";` to use the icons supplied by the apps. On 4.5, these icons are already in use. On 4.6, removing a selection previously applied by Anser restores Papercraft.

For agent settings, use `claude` or `codex` for `NAME`. Select one default agent at most. You can install both agents. This personal profile selects and installs Codex.

```text
agents.codex {
  default = true;
  install = true;
}
```

Anser uses an existing executable first. Otherwise, it uses an available local release or asks mise to install the tool for the account. Mise can require network access. Removing the install preference keeps the installed tool. Removing the default preference clears Anser’s selection.


## Cohere dictation

The installation image sets `dictation.default = "none";` and `menu.dictation = [];`. To use an existing local Cohere build, replace the dictation selection in your personal profile with the following block.

```text
dictation {
  default = "cohere-asr";
  language = "auto";
  stream = true;
  cohere_asr {
    executable = "~/Projects/cohere-asr.c/cohere_asr_dictation";
    model = "~/Projects/cohere-asr.c/cohere-transcribe-2.0-nano";
  }
}
```

Use absolute paths or start with `~/` for the account's home directory. Build the client with `make dictation` in the Cohere project. Run `anser apply --user` to validate the paths and activate the microphone in the bar. The next recording uses the current build.

Press **Alt + Space** to start and again to finish. The microphone menu offers the same controls. Select automatic detection or one of `ar de el en es fr it ja ko nl pl pt vi zh`. A menu choice takes effect at the next recording and lasts until the profile is reapplied. With streaming enabled, words go to the field that has focus as they are confirmed. The user service exits after inserting the final words.

## Package sources and personal launchers

The system setting `aur.enable` defaults to the Omarchy policy. Set it to `false` to disable the AUR helpers, menu entry, and yay. The package rules still apply to installed software. Use `apps.fantasi.enable`, `apps.flowtunes.enable`, and `apps.pi.enable` to select those packages explicitly.

In the personal profile, `agents.panel = ["codex"];` selects the complete list of agents for the panel. Omit the list to use the Omarchy panel. `menu.apps.exclude` takes desktop entry IDs without the suffix. It controls launcher visibility.

Set `agents.codex.version` to `"latest"` or a specific release. Set `agents.codex.auto_update` to a boolean or an interval such as `"4h"`. Set `agents.codex.minimum_release_age` to a duration such as `"3d"`. Omitted options inherit the distribution settings. The update interval controls checks when Codex starts. An explicit `anser update` checks versions within the selected range. Select an exact version to keep that release.
