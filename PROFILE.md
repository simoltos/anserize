# Profile reference

Anser reads settings from an `.asr` file. The defaults in this reference come from the Omarchy 4.5.0 x86_64 image.

## Write a profile

This complete profile enables Ghostty and sets its font size to 14 points.

```text
apps {
  ghostty {
    enable = true;
    font_size_pt = 14;
  }
}
```

Dotted keys give the same result.

```text
apps.ghostty.enable = true;
apps.ghostty.font_size_pt = 14;
```

Save either example as `my.asr` in the project directory. Run these commands in that directory.

```sh
make anser
./anser check my.asr
```

The check reports errors in the syntax, values, or combination of settings. For ISO preparation, put your settings in `profile.asr` in the project directory.

On the installed system, `anser check`, `anser diff`, and `sudo anser apply` read `/etc/anser/profile.asr`. To use another `.asr` file for one command, give its path as the last argument.

## Syntax and defaults

- Assign each key once. End each assignment with `;`. Blocks can contain other blocks and dotted keys.
- Use `true` or `false` for a boolean. Write an integer in decimal notation.
- Put double quotes around strings. Strings accept JSON escape sequences.
- Put a list of strings in square brackets. Separate the strings with commas. Each string in a list must be unique.
- Start a comment with `#`. The comment ends at the end of the line.

Anser uses its dictionary value for each key you omit. An empty profile selects the original settings. Run `./anser defaults` in the project directory to print the dictionary values.

All options apply during ISO preparation. The sections below identify the values you can also change after installation. If you remove an assignment for an image-only option, prepare the ISO again to restore the original value.

On the installed system, `anser diff` compares the profile with the last applied profile and checks for changes on the system. It marks a change that requires a new image with `(image preparation only)`. If any change has this mark, `anser apply` stops before it changes the system.

## Applications and roles

`apps.NAME.enable` is a boolean. It controls whether the application is present. After installation, you can change `apps.foot.enable`. Set the other application selections during ISO preparation.

`apps.NAME.default` takes the complete list of roles for that application. Set roles during ISO preparation. A dash in the table means that the application has no `default` key.

| Application | `enable` default | `default` in the original image | Accepted roles |
| --- | --- | --- | --- |
| `chromium` | `true` | `["browser"]` | `browser`, `pdf` |
| `evince` | `true` | `["pdf"]` | `pdf` |
| `firefox` | `false` | `[]` | `browser`, `pdf` |
| `folio` | `false` | `[]` | `file_manager` |
| `foot` | `true` | `["terminal"]` | `terminal` |
| `ghostty` | `false` | `[]` | `terminal` |
| `moonlight` | `true` | — | — |
| `nautilus` | `true` | `["file_manager"]` | `file_manager` |
| `neovim` | `true` | `["editor"]` | `editor`, `markdown` |
| `obsidian` | `true` | `["markdown"]` | `markdown` |
| `papers` | `true` | `[]` | `pdf` |
| `readest` | `false` | `[]` | `pdf`, `epub` |
| `superwhisper` | `true` | — | — |
| `voxtype` | `false` | — | — |

The `browser` role handles HTTP links, HTTPS links, and HTML files. The `terminal` and `editor` roles set the applications Omarchy starts for those tasks. The `file_manager` role opens directories. The `pdf`, `epub`, and `markdown` roles set the default applications for those file types.

Assign a role to one enabled application. An explicit assignment takes priority over an inherited role. An empty list releases all roles for that application. Disabling an application releases its inherited roles. Folio and Nautilus use the same file manager service. To enable Folio, set `apps.nautilus.enable = false;` in the same profile.

For example, these assignments select Firefox for web links and PDF files.

```text
apps.firefox.enable = true;
apps.firefox.default = ["browser", "pdf"];
```

### Application settings

| Key | Accepted values | ISO default | Change after installation | Effect |
| --- | --- | --- | --- | --- |
| `apps.ghostty.font_size_pt` | Integer from `1` to `2147483647` | `9` | Yes | Sets the font size in points. Enable Ghostty to change the value. |
| `apps.neovim.omarchy` | Boolean | `true` | No | Uses the `omarchy-nvim` package and its LazyVim configuration when Neovim is enabled. Use `false` for stock Neovim. |
| `apps.neovim.cmdline` | `"popup"`, `"bottom"` | `"popup"` | Yes | Selects where Neovim displays commands. Enable Neovim to change the value. An explicit `"popup"` requires the Omarchy configuration. Stock Neovim uses the bottom line. |
| `apps.firefox.exclude_schemes` | `[]`, `["mailto"]` | `[]` | No | Removes Firefox as a handler for the listed URL schemes. Enable Firefox to change the value. |
| `apps.firefox.addons` | List of add-on sources | `[]` | Yes | Selects extensions for the default Firefox profile. Enable Firefox first. |
| `apps.firefox.profiles.NAME.addons` | List of add-on sources | `[]` | Yes | Selects extensions for the Firefox profile named `NAME`. Enable Firefox first. |
| `apps.starship.compact` | Boolean | `false` | No | Uses the compact Starship prompt. |
| `apps.voxtype.choose_model` | Boolean | `false` | No | Shows the model choices when you set up Voxtype. |

### Firefox extensions

The main list applies to the default profile of each desktop user. A named profile receives its own list. Use the profile name shown in `about:profiles`. Put names with spaces or periods in double quotes.

```text
apps.firefox {
  enable = true;
  addons = ["local:copy-url", "local:yt-dlp", "local:whatsapp-slim", "amo:omafox"];
  profiles.lavoro.addons = ["local:copy-url"];
}
```

In this example, the default profile gets four extensions. The other profile, `lavoro`, gets Copy URL. If both lists select the same profile, Anser combines the lists.

- `local:` selects one of the three signed XPI files in the example. Put the files in `.local/firefox-addons/` before you prepare the ISO or run `sudo make install`. Use the names `copy-url.xpi`, `yt-dlp.xpi`, and `whatsapp-slim.xpi`. Anser includes every available file in `/usr/share/anser/firefox-addons/`, with its license notice. You can select one later while offline.
- `amo:` selects a public Firefox extension. Use the short name from its Mozilla Add-ons URL. Anser caches the signed XPI after the first download. An image prepared with that extension includes the cached copy. Omafox also needs a native host and a theme hook. Anser builds the host from verified upstream source and configures the hook for the selected profiles.

Use `anser diff` to see which profile each operation affects. Close a profile before applying changes to its extensions. Firefox verifies the XPI when it installs the extension. Anser provisions the default profile during user setup. If a named profile is missing, create it in Firefox and run `sudo anser apply` again.

To remove an extension that Anser installed, remove its entry from the list. An empty list releases all extensions that Anser installed in that profile. Anser preserves extensions installed by the user. Add the entry again to reinstall the extension.

## Web apps

`webapps.NAME.enable` is a boolean. The ISO default is `true` for each name below. Set these values during ISO preparation. A value of `false` removes the launcher and filters Omarchy shortcuts for that site.

| Group | Supported names |
| --- | --- |
| Google sites | `google_contacts`, `google_maps`, `google_messages`, `google_photos` |
| Other sites | `basecamp`, `discord`, `grok`, `hey`, `zoom` |

HEY handles `mailto` in the original image. Set `webapps.hey.enable = false;` to release this association. An existing user can keep a personal mail application.

## Desktop, menus, and agents

| Key | Accepted values | ISO default | Change after installation | Effect |
| --- | --- | --- | --- | --- |
| `desktop.workspace` | `"dwindle"`, `"scrolling"`, `"floating"` | `"dwindle"` | Yes | Sets the default workspace layout. |
| `desktop.icons.enable` | Boolean | `false` | Yes | Controls desktop icons on floating workspaces. |
| `desktop.icons.size` | `32`, `40`, `56` | `40` | Yes | Sets the icon size in logical pixels. |
| `desktop.icons.spacing` | `4`, `8`, `16` | `8` | Yes | Sets the space between desktop items in logical pixels. |
| `desktop.branding` | `"omarchy"`, `"anser"` | `"omarchy"` | No | Sets the artwork and names on the installed system. Use the ISO tool option `--rebrand` for the installer artwork. |
| `dock.pins` | List of desktop entry IDs | `["org.gnome.Nautilus", "chromium", "foot", "omacalc", "omawrite", "X", "YouTube"]` | No | Sets the complete dock order. Omit the `.desktop` suffix. Anser skips launchers that the profile removes. |
| `menu.terminals` | Any selection from the default list | `["alacritty", "foot", "ghostty", "kitty"]` | No | Sets the terminal choices in the Omarchy menus. |
| `menu.browsers` | Any selection from the default list | `["chromium", "chrome", "brave", "brave-origin", "edge", "firefox", "zen"]` | No | Sets the browser choices in the Omarchy menus. |
| `menu.dictation` | Any selection from the default list | `["superwhisper", "voxtype"]` | No | Sets the dictation choices in the Omarchy menu. |
| `dictation.default` | `"superwhisper"`, `"voxtype"` | `"superwhisper"` | No | Sets the dictation application for new users. An explicit choice requires the application to be enabled. |
| `agents.exclude` | List with any of `"grok"`, `"grokbot"` | `[]` | No | Removes the listed providers from the agent menu and panel. |
| `agents.login_feedback` | Boolean | `false` | No | Shows CLI installation progress and makes the sign-in link available in the agent panel. |
| `agents.NAME.show_in_panel` | Boolean | `true` | Yes | Shows the provider in the top bar agent panel. |
| `agents.NAME.default` | Boolean | `false` | Yes | Selects the default agent for each desktop user. |
| `agents.NAME.install` | Boolean | `false` | Yes | Installs the agent for each desktop user if the executable is missing. |

### Desktop icons

This profile enables desktop icons. Size and spacing are independent preferences.

```text
desktop.icons {
  enable = true;
  size = 40;
  spacing = 8;
}
```

On Omarchy 4.5.0, Anser installs the included desktop component when you enable it. On a system that supplies the component, Anser uses the installed version. Icons appear on floating workspaces. The shell opens files with their default applications and supports transfers between the desktop and Folio.

Anser applies each declared preference to new and existing desktop users. You can set size and spacing separately from visibility. If you omit a setting, Anser releases that preference. It restores the user's earlier value if the current value still matches the value that Anser set. Anser preserves other changes to the shell configuration.

On Omarchy 4.5.0, disabling or omitting `enable` removes the component that Anser installed. A system with native support uses its usual visibility setting when you omit `enable`. Your desktop files and their saved positions remain available.

### Agents

Use `claude` or `codex` for `NAME`. Select one default agent at most. You can install both agents. You can also select a default agent before installation.

```text
agents {
  claude.show_in_panel = false;
  codex {
    default = true;
    install = true;
  }
}
```

In this example, the panel hides Claude Code in the account choices and usage records. The user can still select Claude Code in the Omarchy settings.

Anser saves the default agent in the user's Omarchy settings. If you remove the default selection, Anser restores the previous choice. If the user has since selected another agent, Anser keeps that choice.

With `install = true`, Anser adds the agent files and public release information to the ISO. During user setup, Anser installs the files in the user's mise directory. The release information lets mise start the agent offline after installation. On an existing system, Anser uses an available executable first. If the system has no local copy, mise needs network access to install the agent.

**If you remove `install = true` or set `install = false`, Anser keeps the installed agent.** The user's mise settings continue to control updates. For an application, `apps.NAME.enable` controls its presence. If you omit `enable`, Anser uses the ISO default for that application.

## Extra packages

`packages.extra` takes a list of package names. Its ISO default is `[]`. You can change this list after installation.

```text
packages.extra = ["krita"];
```

Use package names from the configured repositories. This works for packages that have no entry in the Anser dictionary. Use lowercase ASCII letters, digits, or the characters `@._+-`. A package name can have up to 255 bytes and cannot start with a period or hyphen.

If the profile disables an application, enable it before adding its package. When you remove an extra from the list, Anser keeps packages you already had. It removes an extra that it installed if the profile no longer requires that package.
