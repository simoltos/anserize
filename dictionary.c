#include "anser.h"

#include <ctype.h>
#include <limits.h>
#include <regex.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

enum role {
    BROWSER, TERMINAL, EDITOR, FILE_MANAGER, PDF, EPUB, MARKDOWN, MAILTO, ROLE_COUNT
};

static const char *const roles[] = {
    "browser", "terminal", "editor", "file_manager", "pdf", "epub", "markdown", "mailto"
};

#define ROLE(n) (1u << (n))

struct application {
    const char *name;
    const char *package;
    const char *desktop;
    bool present;
    unsigned original_roles;
    unsigned supported_roles;
};

static const struct application apps[] = {
    {"chromium", "chromium", "chromium.desktop", true, ROLE(BROWSER), ROLE(BROWSER) | ROLE(PDF)},
    {"evince", "evince", "org.gnome.Evince.desktop", true, ROLE(PDF), ROLE(PDF)},
    {"firefox", "firefox", "firefox.desktop", false, 0, ROLE(BROWSER) | ROLE(PDF)},
    {"folio", "folio", "folio.desktop", false, 0, ROLE(FILE_MANAGER)},
    {"foot", "foot", "foot.desktop", true, ROLE(TERMINAL), ROLE(TERMINAL)},
    {"ghostty", "ghostty", "com.mitchellh.ghostty.desktop", false, 0, ROLE(TERMINAL)},
    {"google_chrome", "google-chrome", "google-chrome.desktop", false, 0, ROLE(BROWSER) | ROLE(PDF)},
    {"moonlight", "moonlight-qt", "com.moonlight_stream.Moonlight.desktop", true, 0, 0},
    {"nautilus", "nautilus", "org.gnome.Nautilus.desktop", true, ROLE(FILE_MANAGER), ROLE(FILE_MANAGER)},
    {"neovim", "neovim", "nvim.desktop", true, ROLE(EDITOR), ROLE(EDITOR) | ROLE(MARKDOWN)},
    {"obsidian", "obsidian", "obsidian.desktop", true, ROLE(MARKDOWN), ROLE(MARKDOWN)},
    {"papers", "papers", "org.gnome.Papers.desktop", true, 0, ROLE(PDF)},
    {"readest", "readest", "com.bilingify.readest.desktop", false, 0, ROLE(PDF) | ROLE(EPUB)},
    {"superwhisper", "superwhisper-bin", NULL, true, 0, 0},
    {"voxtype", "voxtype-bin", NULL, false, 0, 0},
    {"pi", "pi-coding-agent", "omarchy-agent-pi.desktop", true, 0, 0},
    {"fantasi", "fantasi", "fantasi.desktop", true, 0, 0},
    {"flowtunes", "flowtunes", "flowtunes.desktop", true, 0, 0},
    {"qemu", "qemu-desktop", NULL, false, 0, 0},
};

struct webapp {
    const char *name;
    const char *desktop;
    const char *host;
};

static const struct webapp webapps[] = {
    {"basecamp", "Basecamp.desktop", "launchpad.37signals.com"},
    {"discord", "Discord.desktop", "discord.com"},
    {"google_contacts", "Google Contacts.desktop", "contacts.google.com"},
    {"google_maps", "Google Maps.desktop", "maps.google.com"},
    {"google_messages", "Google Messages.desktop", "messages.google.com"},
    {"google_photos", "Google Photos.desktop", "photos.google.com"},
    {"grok", "Grok.desktop", "grok.com"},
    {"hey", "HEY.desktop", "app.hey.com"},
    {"zoom", "Zoom.desktop", "app.zoom.us"},
};

struct setting {
    const char *name;
    const char *original;
    const char *choices;
};

static const struct setting settings[] = {
    {"apps.ghostty.font_size_pt", "9", NULL},
    {"apps.neovim.omarchy", "true", NULL},
    {"apps.neovim.cmdline", "\"popup\"", "popup bottom"},
    {"apps.neovim.completion", "\"automatic\"", "automatic manual"},
    {"apps.firefox.exclude_schemes", "[]", "mailto"},
    {"apps.firefox.addons", "[]", NULL},
    {"apps.starship.compact", "false", NULL},
    {"apps.voxtype.choose_model", "false", NULL},
    {"desktop.workspace", "\"dwindle\"", "dwindle scrolling floating"},
    {"desktop.stay_awake.mode", "\"omarchy\"", "omarchy system"},
    {"desktop.touchpad.natural_scroll", "false", NULL},
    {"desktop.touchpad.workspace_swipe", "false", NULL},
    {"desktop.workspaces.dynamic", "true", NULL},
    {"desktop.icons.provider", "false", NULL},
    {"desktop.icons.enable", "false", NULL},
    {"desktop.icons.size", "40", "32 40 56"},
    {"desktop.icons.spacing", "8", "4 8 16"},
    {"desktop.icon_set", "\"original\"", "original papercraft arcade anser-classic"},
    {"desktop.branding", "\"omarchy\"", "omarchy anser"},
    {"bar.workspaces.style", "\"numbers\"", "numbers dots"},
    {"bar.system_menu.enable", "false", NULL},
    {"bar.passwordless_sudo.shortcut", "false", NULL},
    {"dock.pins", "[\"org.gnome.Nautilus\",\"chromium\",\"foot\",\"omacalc\",\"omawrite\",\"X\",\"YouTube\"]", NULL},
    {"menu.terminals", "[\"alacritty\",\"foot\",\"ghostty\",\"kitty\"]", "alacritty foot ghostty kitty"},
    {"menu.browsers", "[\"chromium\",\"chrome\",\"brave\",\"brave-origin\",\"edge\",\"firefox\",\"zen\"]",
     "chromium chrome brave brave-origin edge firefox zen"},
    {"menu.dictation", "[\"superwhisper\",\"voxtype\"]", "superwhisper voxtype"},
    {"dictation.default", "\"superwhisper\"", "superwhisper voxtype cohere-asr none"},
    {"dictation.language", "\"auto\"", "auto ar de el en es fr it ja ko nl pl pt vi zh"},
    {"dictation.stream", "false", NULL},
    {"dictation.cohere_asr.executable", "\"\"", NULL},
    {"dictation.cohere_asr.model", "\"\"", NULL},
    {"agents.exclude", "[]", "grok grokbot"},
    {"agents.login_feedback", "false", NULL},
    {"aur.enable", "true", NULL},
    {"agents.panel", "[]", NULL},
    {"agents.codex.version", "\"latest\"", NULL},
    {"agents.codex.auto_update", "\"4h\"", NULL},
    {"agents.codex.minimum_release_age", "\"0s\"", NULL},
    {"menu.apps.exclude", "[]", NULL},
    {"packages.install", "[]", NULL},
};

static const char *const agents[] = {"claude", "codex", "pi"};

#define LENGTH(a) (sizeof (a) / sizeof *(a))

static json_object *role_list(unsigned mask)
{
    json_object *list = json_object_new_array();
    for (size_t i = 0; i < ROLE_COUNT; i++)
        if (mask & ROLE(i))
            json_object_array_add(list, json_object_new_string(roles[i]));
    return list;
}

static const char *app_key(const struct application *app, const char *option)
{
    return strf("apps.%s.%s", app->name, option);
}

json_object *defaults(void)
{
    json_object *all = json_object_new_object();
    for (size_t i = 0; i < LENGTH(apps); i++) {
        const struct application *app = &apps[i];
        json_object_object_add(all, app_key(app, "enable"), json_object_new_boolean(app->present));
        if (app->supported_roles)
            json_object_object_add(all, app_key(app, "default"), role_list(app->original_roles));
    }
    for (size_t i = 0; i < LENGTH(webapps); i++)
        json_object_object_add(all, strf("webapps.%s.enable", webapps[i].name), json_object_new_boolean(true));
    for (size_t i = 0; i < LENGTH(settings); i++)
        json_object_object_add(all, settings[i].name, parse_json(settings[i].original));
    for (size_t i = 0; i < LENGTH(agents); i++) {
        json_object_object_add(all, strf("agents.%s.default", agents[i]), json_object_new_boolean(false));
        json_object_object_add(all, strf("agents.%s.install", agents[i]), json_object_new_boolean(false));
        json_object_object_add(all, strf("agents.%s.show_in_panel", agents[i]), json_object_new_boolean(true));
    }
    return all;
}

void show_defaults(void)
{
    json_object *all = defaults();
    puts("# Omarchy 4.5.0 x86_64");
    json_object_object_foreach(all, name, default_value) {
        printf("%s = %s;\n", name, json_object_to_json_string_ext(default_value, JSON_C_TO_STRING_SPACED));
    }
    json_object_put(all);
}

static bool match_word(const char *choices, const char *word)
{
    size_t length = strlen(word);
    for (const char *p = choices; *p;) {
        size_t next = strcspn(p, " ");
        if (length == next && strncmp(p, word, length) == 0)
            return true;
        p += next + (p[next] == ' ');
    }
    return false;
}

bool package_name(const char *name)
{
    return *name && *name != '-' && *name != '.' &&
           strlen(name) <= 255 &&
           strspn(name, "abcdefghijklmnopqrstuvwxyz0123456789@._+-") == strlen(name);
}

static bool desktop_id(const char *name)
{
    return *name && *name != '.' && strlen(name) <= 255 &&
           strspn(name, "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789 ._+-@") == strlen(name);
}

static bool has_string(json_object *array, const char *item)
{
    for (size_t i = 0; i < json_object_array_length(array); i++)
        if (strcmp(json_object_get_string(json_object_array_get_idx(array, i)), item) == 0)
            return true;
    return false;
}

static void add_name(json_object *array, const char *item)
{
    if (item && !has_string(array, item))
        json_object_array_add(array, json_object_new_string(item));
}

static json_object *section(json_object *plan, const char *key)
{
    json_object *object = get(plan, key);
    if (!object) {
        object = json_object_new_object();
        json_object_object_add(plan, key, object);
    }
    return object;
}

static void assign(json_object *plan, const char *key, const char *option, json_object *value)
{
    json_object_object_add(section(plan, key), option, json_object_get(value));
}

static void assign_string(json_object *plan, const char *key, const char *option, const char *value)
{
    put_string(section(plan, key), option, value);
}

static void assign_bool(json_object *plan, const char *key, const char *option)
{
    json_object_object_add(section(plan, key), option, json_object_new_boolean(true));
}

static bool changed(json_object *all, json_object *base, const char *name)
{
    return !json_object_equal(get(all, name), get(base, name));
}

static void copy_change(json_object *plan, json_object *all, json_object *base,
                        const char *name, const char *target, const char *option)
{
    if (changed(all, base, name))
        assign(plan, target, option, get(all, name));
}

static int assigned_line(json_object *overrides, const char *name)
{
    return json_object_get_int(get(get(overrides, name), "line"));
}

static void agent_plan(json_object *plan, json_object *all, json_object *overrides, const char *source)
{
    const char *selected = NULL;
    int selected_line = 0;
    json_object *hidden = json_object_new_array();
    json_object *required = json_object_new_array();
    for (size_t i = 0; i < LENGTH(agents); i++) {
        const char *agent = agents[i];
        const char *key = strf("agents.%s.default", agent);
        if (json_object_get_boolean(get(all, key))) {
            int line = assigned_line(overrides, key);
            if (selected)
                fatal("%s:%d: %s and agents.%s.default (line %d) both select a default agent.",
                      source, line, key, selected, selected_line);
            selected = agent;
            selected_line = line;
        }
        if (json_object_get_boolean(get(all, strf("agents.%s.install", agent))))
            add_name(required, agent);
        if (!json_object_get_boolean(get(all, strf("agents.%s.show_in_panel", agent))))
            add_name(hidden, agent);
    }
    if (selected)
        assign_string(plan, "agents", "default", selected);
    if (json_object_array_length(required))
        assign(plan, "agents", "install", required);
    if (json_object_array_length(hidden))
        assign(plan, "agents", "hide_in_panel", hidden);
    json_object_put(required);
    json_object_put(hidden);
}

static void validate_value(const char *file, int line, const char *name,
                           json_object *value, json_object *original)
{
    enum json_type type = json_object_get_type(original);
    if (!strcmp(name, "agents.codex.auto_update") && json_object_is_type(value, json_type_boolean)) return;
    if (!json_object_is_type(value, type))
        fatal("%s:%d: %s requires %s.", file, line, name, json_type_to_name(type));
    for (size_t i = 0; i < LENGTH(settings); i++) {
        const struct setting *setting = &settings[i];
        if (strcmp(setting->name, name) || !setting->choices)
            continue;
        if ((type == json_type_string || type == json_type_int) &&
            !match_word(setting->choices, json_object_get_string(value)))
            fatal("%s:%d: Use one of [%s] for %s.", file, line, setting->choices, name);
        if (type == json_type_array)
            for (size_t j = 0; j < json_object_array_length(value); j++)
                if (!match_word(setting->choices, json_object_get_string(json_object_array_get_idx(value, j))))
                    fatal("%s:%d: Use values from [%s] for %s.", file, line, setting->choices, name);
    }
    if (!strcmp(name, "agents.codex.version")) {
        const char *v = json_object_get_string(value);
        if (strcmp(v, "latest")) {
            regex_t release;
            const char *pattern = "^(0|[1-9][0-9]*)\\.(0|[1-9][0-9]*)\\.(0|[1-9][0-9]*)"
                                  "(-[A-Za-z0-9-]+(\\.[A-Za-z0-9-]+)*)?(\\+[A-Za-z0-9-]+(\\.[A-Za-z0-9-]+)*)?$";
            if (regcomp(&release, pattern, REG_EXTENDED | REG_NOSUB))
                fatal("Cannot compile the Codex release pattern.");
            bool invalid = strlen(v) > 80 || regexec(&release, v, 0, NULL, 0) != 0;
            regfree(&release);
            if (invalid)
                fatal("%s:%d: Use latest or an exact Codex release such as 0.172.0.", file, line);
        }
    }
    if (!strcmp(name, "agents.codex.auto_update") || !strcmp(name, "agents.codex.minimum_release_age")) {
        const char *v = json_object_get_string(value);
        size_t digits = strspn(v, "0123456789");
        if (!digits || digits > 8 || strlen(v + digits) != 1 || !strchr("smhdw", v[digits]))
            fatal("%s:%d: Use a duration such as 4h or 3d for %s.", file, line, name);
    }
    if (type == json_type_int && (json_object_get_int64(value) < 1 || json_object_get_int64(value) > INT_MAX))
        fatal("%s:%d: %s needs a positive integer.", file, line, name);
    if (type == json_type_array) {
        json_object *seen = json_object_new_array();
        for (size_t i = 0; i < json_object_array_length(value); i++) {
            const char *item = json_object_get_string(json_object_array_get_idx(value, i));
            if (has_string(seen, item))
                fatal("%s:%d: Repeated value %s in %s.", file, line, item, name);
            add_name(seen, item);
            if ((!strcmp(name, "packages.install") && !package_name(item)) ||
                ((!strcmp(name, "dock.pins") || !strcmp(name, "menu.apps.exclude")) && !desktop_id(item)) ||
                (!strcmp(name, "agents.panel") && !package_name(item)))
                fatal("%s:%d: Invalid name %s in %s.", file, line, item, name);
        }
        json_object_put(seen);
    }
}

static bool app_enabled(json_object *all, const char *name)
{
    return json_object_get_boolean(get(all, strf("apps.%s.enable", name)));
}

const char *addon_profile(const char *key)
{
    if (strncmp(key, FIREFOX_PROFILES ".", sizeof FIREFOX_PROFILES))
        return NULL;
    const char *name = key + sizeof FIREFOX_PROFILES;
    if (!ends_with(name, ".addons") || strlen(name) <= strlen(".addons"))
        return NULL;
    return strf("%.*s", (int)(strlen(name) - strlen(".addons")), name);
}

static void validate_addons(json_object *list, const char *file, int line)
{
    for (size_t i = 0; i < json_object_array_length(list); i++) {
        const char *ref = json_object_get_string(json_object_array_get_idx(list, i));
        if (!strcmp(ref, "local:copy-url") || !strcmp(ref, "local:yt-dlp") ||
            !strcmp(ref, "local:whatsapp-slim"))
            continue;
        if (strncmp(ref, "amo:", 4) || !ref[4] || strlen(ref + 4) > 255)
            fatal("%s:%d: Invalid Firefox add-on %s. Use a known local name or amo:slug.", file, line, ref);
        for (const unsigned char *p = (const unsigned char *)ref + 4; *p; p++)
            if (*p < 128 && !isalnum(*p) && !strchr("-_~", *p))
                fatal("%s:%d: Invalid character in the Mozilla add-on name %s.", file, line, ref);
    }
}

static void require_app(json_object *all, json_object *base, json_object *overrides, const char *file,
                        const char *option, const char *app)
{
    int line = assigned_line(overrides, option);
    if (line && changed(all, base, option) && !app_enabled(all, app))
        fatal("%s:%d: %s requires apps.%s.enable = true.", file, line, option, app);
}

bool personal_option(const char *key)
{
    const char *const exact[] = {
        "apps.ghostty.font_size_pt", "apps.neovim.cmdline", "apps.neovim.completion",
        "apps.firefox.addons", "apps.starship.compact",
        "desktop.workspace", "desktop.touchpad.natural_scroll", "desktop.touchpad.workspace_swipe",
        "desktop.workspaces.dynamic", "desktop.icons.enable", "desktop.icons.size", "desktop.icons.spacing",
        "desktop.icon_set", "desktop.stay_awake.mode", "bar.workspaces.style", "bar.system_menu.enable",
        "bar.passwordless_sudo.shortcut",
        "dock.pins", "menu.terminals", "menu.browsers", "menu.dictation", "dictation.default",
        "dictation.language", "dictation.stream", "dictation.cohere_asr.executable", "dictation.cohere_asr.model",
    };
    for (size_t i = 0; i < LENGTH(exact); i++)
        if (!strcmp(key, exact[i]))
            return true;
    if (!strncmp(key, "apps.", 5) && ends_with(key, ".default")) return true;
    return !strcmp(key, "agents.panel") || !strcmp(key, "menu.apps.exclude") ||
           !strcmp(key, "agents.codex.version") || !strcmp(key, "agents.codex.auto_update") ||
           !strcmp(key, "agents.codex.minimum_release_age") || addon_profile(key) ||
           (!strncmp(key, "agents.", 7) && (ends_with(key, ".default") || ends_with(key, ".install")));
}

void check_scope(json_object *options, const char *source, bool user)
{
    json_object *base = defaults();
    json_object_object_foreach(options, key, entry) {
        int line = json_object_get_int(get(entry, "line"));
        if (!get(base, key) && !addon_profile(key))
            fatal("%s:%d: Unknown option %s.", source, line, key);
        if (personal_option(key) != user)
            fatal("%s:%d: %s belongs in %s.profile.asr.", source, line, key, user ? "root" : "user");
    }
    json_object_put(base);
}

static void dictation_plan(json_object *plan, json_object *all, json_object *options, const char *source)
{
    const char *backend = string_at(all, "dictation.default");
    if (get(options, "dictation.default"))
        assign_string(plan, "dictation", "default", backend);
    if (strcmp(backend, "cohere-asr"))
        return;

    const char *paths[] = {"executable", "model"};
    for (size_t i = 0; i < LENGTH(paths); i++) {
        const char *key = strf("dictation.cohere_asr.%s", paths[i]);
        const char *value = string_at(all, key);
        if ((value[0] != '/' && strncmp(value, "~/", 2)) || strpbrk(value, "\r\n"))
            fatal("%s:%d: Set %s to an absolute path or a path starting with ~/.", source,
                  assigned_line(options, get(options, key) ? key : "dictation.default"), key);
        assign_string(plan, "dictation", paths[i], value);
    }
    assign(plan, "dictation", "language", get(all, "dictation.language"));
    assign(plan, "dictation", "stream", get(all, "dictation.stream"));
    assign_bool(plan, "shell", "cohere");
}

json_object *user_plan(json_object *options, const char *source)
{
    check_scope(options, source, true);
    json_object *plan = json_object_new_object();
    json_object *all = defaults(), *base = defaults();
    json_object_object_foreach(options, key, entry) {
        const char *name = addon_profile(key);
        json_object *value = get(entry, "value");
        int line = json_object_get_int(get(entry, "line"));
        if (name)
            json_object_object_add(base, key, json_object_new_array());
        validate_value(source, line, key, value, get(base, key));
        if (name || !strcmp(key, "apps.firefox.addons")) {
            validate_addons(value, source, line);
            if (name)
                json_object_object_add(section(section(plan, "browser"), "profiles"),
                                       name, json_object_get(value));
        }
        json_object_object_add(all, key, json_object_get(value));
    }
    assign(plan, "ghostty", "font_size_pt", get(all, "apps.ghostty.font_size_pt"));
    if (get(options, "apps.ghostty.font_size_pt"))
        assign_bool(plan, "ghostty", "explicit");
    assign(plan, "editor", "cmdline", get(all, "apps.neovim.cmdline"));
    assign(plan, "editor", "completion", get(all, "apps.neovim.completion"));
    copy_change(plan, all, base, "desktop.workspace", "workspace", "default");
    assign(plan, "hyprland", "natural_scroll", get(all, "desktop.touchpad.natural_scroll"));
    assign(plan, "hyprland", "workspace_swipe", get(all, "desktop.touchpad.workspace_swipe"));
    assign(plan, "hyprland", "dynamic_workspaces", get(all, "desktop.workspaces.dynamic"));
    bool system_awake = !strcmp(string_at(all, "desktop.stay_awake.mode"), "system");
    if (system_awake) {
        assign_bool(plan, "shell", "system_awake");
        assign_bool(plan, "menu", "system_awake");
        assign_bool(plan, "hyprland", "system_awake");
    }
    if (get(options, "desktop.touchpad.natural_scroll") || get(options, "desktop.touchpad.workspace_swipe") ||
        get(options, "desktop.workspaces.dynamic") || system_awake)
        assign_bool(plan, "hyprland", "explicit");
    assign(plan, "browser", "addons", get(all, "apps.firefox.addons"));
    assign(plan, "dock", "pins", get(all, "dock.pins"));
    if (get(options, "bar.workspaces.style"))
        assign(plan, "shell", "workspace_style", get(all, "bar.workspaces.style"));
    assign(plan, "shell", "system_menu", get(all, "bar.system_menu.enable"));
    assign(plan, "shell", "sudo_shortcut", get(all, "bar.passwordless_sudo.shortcut"));
    if (get(options, "desktop.icon_set"))
        assign(plan, "shell", "icon_set", get(all, "desktop.icon_set"));
    assign(plan, "menu", "terminals", get(all, "menu.terminals"));
    assign(plan, "menu", "browsers", get(all, "menu.browsers"));
    assign(plan, "menu", "dictation", get(all, "menu.dictation"));
    assign(plan, "starship", "compact", get(all, "apps.starship.compact"));
    dictation_plan(plan, all, options, source);
    const char *const icon_options[] = {"enable", "size", "spacing"};
    for (size_t i = 0; i < LENGTH(icon_options); i++) {
        const char *name = strf("desktop.icons.%s", icon_options[i]);
        if (!strcmp(icon_options[i], "enable") || get(options, name))
            assign(plan, "desktop_icons", icon_options[i], get(all, name));
    }
    for (size_t i = 0; i < LENGTH(apps); i++) {
        const struct application *app = &apps[i];
        const char *key = app_key(app, "default");
        json_object *values = get(get(options, key), "value");
        if (!values) continue;
        for (size_t j = 0; j < json_object_array_length(values); j++) {
            const char *name = json_object_get_string(json_object_array_get_idx(values, j));
            size_t r = 0;
            while (r < ROLE_COUNT && strcmp(name, roles[r])) r++;
            if (r == ROLE_COUNT || !(app->supported_roles & ROLE(r)) || get(get(plan, "roles"), name))
                fatal("%s:%d: Invalid or duplicate application role %s.", source, assigned_line(options, key), name);
            assign_string(plan, "roles", name, app->desktop);
        }
    }
    assign(plan, "menu", "exclude", get(all, "menu.apps.exclude"));
    if (get(options, "agents.panel")) assign(plan, "agents", "panel", get(all, "agents.panel"));
    const char *const fields[] = {"version", "auto_update", "minimum_release_age"};
    for (size_t i = 0; i < LENGTH(fields); i++) {
        const char *key = strf("agents.codex.%s", fields[i]);
        if (get(options, key)) assign(plan, "codex_policy", fields[i], get(all, key));
    }
    agent_plan(plan, all, options, source);
    json_object_put(all);
    json_object_put(base);
    return plan;
}

json_object *make_plan(json_object *overrides, const char *source)
{
    json_object *base = defaults();
    json_object *all = defaults();
    json_object_object_foreach(overrides, name, assignment) {
        if (addon_profile(name))
            json_object_object_add(base, name, json_object_new_array());
        json_object *original = get(base, name);
        int line = json_object_get_int(get(assignment, "line"));
        if (!original)
            fatal("%s:%d: Unknown option %s.", source, line, name);
        json_object *value = get(assignment, "value");
        validate_value(source, line, name, value, original);
        if (!strcmp(name, "apps.firefox.addons") || addon_profile(name))
            validate_addons(value, source, line);
        json_object_object_add(all, name, json_object_get(value));
    }
    require_app(all, base, overrides, source, "apps.ghostty.font_size_pt", "ghostty");
    require_app(all, base, overrides, source, "apps.firefox.exclude_schemes", "firefox");
    require_app(all, base, overrides, source, "apps.firefox.addons", "firefox");
    require_app(all, base, overrides, source, "apps.neovim.cmdline", "neovim");
    require_app(all, base, overrides, source, "apps.neovim.completion", "neovim");
    if (app_enabled(all, "folio") && app_enabled(all, "nautilus"))
        fatal("%s: Folio and Nautilus share a file manager service. Turn off one of these applications.", source);

    json_object *plan = json_object_new_object();
    json_object_object_foreach(overrides, profile_key, entry) {
        const char *profile_name = addon_profile(profile_key);
        if (profile_name) {
            require_app(all, base, overrides, source, profile_key, "firefox");
            json_object *list = get(entry, "value");
            if (json_object_array_length(list))
                json_object_object_add(section(section(plan, "browser"), "profiles"),
                                       profile_name, json_object_get(list));
        }
    }
    json_object *install = json_object_new_array();
    json_object *remove = json_object_new_array();
    json_object *launchers = json_object_new_array();
    json_object *hosts = json_object_new_array();

    for (size_t i = 0; i < LENGTH(apps); i++) {
        const struct application *app = &apps[i];
        bool enabled = app_enabled(all, app->name);
        const char *enabled_key = app_key(app, "enable");
        /* These apps joined the distribution in 4.6. An omitted setting follows the installed release. */
        if (match_word("pi fantasi flowtunes google_chrome", app->name) && !assigned_line(overrides, enabled_key))
            continue;
        assign(plan, "package_apps", app->package, get(all, enabled_key));
        if (enabled && (!app->present || assigned_line(overrides, enabled_key)))
            add_name(install, app->package);
        if (!enabled && (app->present || assigned_line(overrides, enabled_key))) {
            add_name(remove, app->package);
            add_name(launchers, app->desktop);
        }
    }

    for (size_t i = 0; i < LENGTH(webapps); i++) {
        const struct webapp *app = &webapps[i];
        if (!json_object_get_boolean(get(all, strf("webapps.%s.enable", app->name)))) {
            add_name(launchers, app->desktop);
            add_name(hosts, app->host);
        }
    }
    if (app_enabled(all, "folio")) {
        add_name(install, "poppler");
        add_name(install, "gvfs-smb");
        add_name(install, "gvfs-nfs");
    }
    if (app_enabled(all, "readest"))
        assign_string(plan, "files", "reader", "com.bilingify.readest.desktop");
    if (has_string(remove, "nautilus"))
        add_name(remove, "nautilus-python");
    if (has_string(remove, "papers"))
        add_name(remove, "sushi");

    bool with_neovim = app_enabled(all, "neovim");
    bool with_omarchy = with_neovim && json_object_get_boolean(get(all, "apps.neovim.omarchy"));
    json_object_object_add(section(plan, "package_apps"), "omarchy-nvim", json_object_new_boolean(with_omarchy));
    if (!with_omarchy) {
        assign_bool(plan, "editor", "stock_neovim");
        if (with_neovim)
            add_name(install, "neovim");
        else
            assign_bool(plan, "editor", "remove_neovim");
        if (assigned_line(overrides, "apps.neovim.cmdline") &&
            !strcmp(string_at(all, "apps.neovim.cmdline"), "popup"))
            fatal("%s:%d: cmdline = \"popup\" requires apps.neovim.omarchy = true.",
                  source, assigned_line(overrides, "apps.neovim.cmdline"));
    } else {
        copy_change(plan, all, base, "apps.neovim.cmdline", "editor", "cmdline");
    }
    if (app_enabled(all, "firefox")) {
        assign_bool(plan, "browser", "enabled");
        copy_change(plan, all, base, "apps.firefox.addons", "browser", "addons");
        copy_change(plan, all, base, "apps.firefox.exclude_schemes", "browser", "exclude_schemes");
        put_string(section(section(plan, "browser"), "firefox_sites"), "ChatGPT", "https://chatgpt.com");
    }

    json_object *extras = get(all, "packages.install");
    for (size_t i = 0; i < json_object_array_length(extras); i++) {
        const char *package = json_object_get_string(json_object_array_get_idx(extras, i));
        for (size_t j = 0; j < LENGTH(apps); j++)
            if (!strcmp(package, apps[j].package) && !app_enabled(all, apps[j].name))
                fatal("%s:%d: Use apps.%s.enable to install %s.", source,
                      assigned_line(overrides, "packages.install"), apps[j].name, package);
        if (has_string(remove, package) || (!with_omarchy && !strcmp(package, "omarchy-nvim")))
            fatal("%s:%d: %s is disabled by this profile.", source, assigned_line(overrides, "packages.install"), package);
        add_name(install, package);
    }

    // Forward only explicit preferences. Omission releases settings in existing user homes.
    if (json_object_get_boolean(get(all, "desktop.icons.provider")))
        assign_bool(plan, "desktop_icons", "enable");
    assign(plan, "aur", "enable", get(all, "aur.enable"));
    if (!json_object_get_boolean(get(all, "aur.enable"))) {
        const char *const helpers[] = {"yay", "yay-bin", "yay-git", "paru", "paru-bin", "paru-git"};
        for (size_t i = 0; i < LENGTH(helpers); i++) {
            if (has_string(extras, helpers[i]))
                fatal("%s: %s conflicts with aur.enable = false.", source, helpers[i]);
            add_name(remove, helpers[i]);
            assign(plan, "package_apps", helpers[i], get(all, "aur.enable"));
        }
    }
    copy_change(plan, all, base, "apps.voxtype.choose_model", "dictation", "choose_model");
    copy_change(plan, all, base, "agents.exclude", "agents", "exclude");
    copy_change(plan, all, base, "agents.login_feedback", "agents", "login_feedback");
    agent_plan(plan, all, overrides, source);
    if (changed(all, base, "desktop.branding"))
        assign_bool(plan, "branding", "desktop");
    const char *choice = string_at(all, "dictation.default");
    if (assigned_line(overrides, "dictation.default")) {
        if (!app_enabled(all, choice))
            fatal("%s:%d: dictation.default requires the selected application to be enabled.", source,
                  assigned_line(overrides, "dictation.default"));
    }
    if (changed(all, base, "dictation.default")) {
        assign_string(plan, "dictation", "default", choice);
    } else if (!app_enabled(all, "superwhisper")) {
        assign_string(plan, "dictation", "clear_if", "superwhisper");
    }

    if (json_object_array_length(install))
        assign(plan, "packages", "install", install);
    if (json_object_array_length(remove))
        assign(plan, "packages", "remove", remove);
    if (json_object_array_length(launchers))
        assign(plan, "applications", "remove", launchers);
    if (json_object_array_length(hosts))
        assign(plan, "bindings", "exclude_web_hosts", hosts);

    json_object_put(install);
    json_object_put(remove);
    json_object_put(launchers);
    json_object_put(hosts);
    json_object_put(all);
    json_object_put(base);
    return plan;
}
