#include "anser.h"

#include <errno.h>
#include <fcntl.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/file.h>
#include <unistd.h>

#define PROFILE "/etc/anser/profile.asr"
#define STATE "/var/lib/anser"
#define APPLIED STATE "/applied.asr"
#define HANDLER "/usr/lib/anser/handle-system.py"

static const char usage[] = "Usage: anser {diff|apply|check} [FILE.asr]\n"
                            "       anser defaults\n";

static bool live_key(const char *name)
{
    return addon_profile(name) || !strcmp(name, "apps.firefox.addons") ||
           !strncmp(name, "desktop.icons.", 14) ||
           (!strncmp(name, "agents.", 7) &&
            (ends_with(name, ".show_in_panel") || ends_with(name, ".install") || ends_with(name, ".default"))) ||
           !strcmp(name, "apps.foot.enable") || !strcmp(name, "packages.extra") ||
           !strcmp(name, "apps.ghostty.font_size_pt") ||
           !strcmp(name, "apps.neovim.cmdline") || !strcmp(name, "desktop.workspace");
}

static bool show_changes(json_object *previous, json_object *next)
{
    bool supported = true;
    json_object *base = defaults();
    json_object *profiles[] = {previous, next};
    for (size_t i = 0; i < 2; i++) {
        if (!profiles[i]) continue;
        json_object_object_foreach(profiles[i], name, entry) {
            (void)entry;
            if (addon_profile(name))
                json_object_object_add(base, name, json_object_new_array());
        }
    }
    json_object_object_foreach(base, key, original) {
        json_object *before = get(get(previous, key), "value");
        json_object *after = get(get(next, key), "value");
        if (strncmp(key, "desktop.icons.", 14)) {
            if (!before) before = original;
            if (!after) after = original;
        }
        if (!json_object_equal(before, after)) {
            printf("%s: %s -> %s%s\n", key, before ? json_object_to_json_string(before) : "inherited",
                   after ? json_object_to_json_string(after) : "inherited",
                   previous && !live_key(key) ? " (image preparation only)" : "");
            if (previous && !live_key(key))
                supported = false;
        }
    }
    json_object_put(base);
    return supported;
}

int main(int argc, char **argv)
{
    atexit(free_strings);
    if (argc == 2 && (!strcmp(argv[1], "--help") || !strcmp(argv[1], "-h"))) {
        fputs(usage, stdout);
        return 0;
    }
    if (argc == 2 && !strcmp(argv[1], "defaults")) {
        show_defaults();
        return 0;
    }
    if (argc < 2 || argc > 3) {
        fputs(usage, stderr);
        return 1;
    }
    const char *action = argv[1];
    bool apply = !strcmp(action, "apply");
    bool check = !strcmp(action, "check");
    if (!apply && !check && strcmp(action, "diff"))
        fatal("%s", usage);
    const char *path = argc == 3 ? argv[2] : PROFILE;
    int lock = -1;
    if (!check) {
        if (access("/usr/share/omarchy/version", R_OK) != 0 || access(HANDLER, X_OK) != 0)
            fatal("Install the Anser runtime on Omarchy before using %s.", action);
        if (apply && geteuid() != 0)
            fatal("Run anser apply as root.");
        lock = open(STATE, O_DIRECTORY | O_RDONLY | O_NOFOLLOW | O_CLOEXEC);
        if (lock < 0 || flock(lock, apply ? LOCK_EX : LOCK_SH) < 0)
            system_error("Cannot lock", STATE);
    }
    const char *contents = read_file(path);
    json_object *options = parse_asr(path, contents);
    json_object *plan = make_plan(options, path);
    if (check) {
        puts("The profile is valid.");
    } else {
        bool saved = regular(APPLIED, NULL);
        const char *old = saved ? read_file(APPLIED) : NULL;
        json_object *previous = old ? parse_asr(APPLIED, old) : NULL;
        bool supported = show_changes(previous, options);
        if (apply && !supported)
            fatal("The listed settings can currently change only during image preparation.");
        json_object *request = json_object_new_object();
        json_object_object_add(request, "plan", json_object_get(plan));
        json_object_object_add(request, "previous", previous ? make_plan(previous, APPLIED) : NULL);
        json_object *stock = defaults();
        json_object *extra = get(get(options, "packages.extra"), "value");
        json_object *foot = get(get(options, "apps.foot.enable"), "value");
        json_object_object_add(request, "extras", json_object_get(extra ? extra : get(stock, "packages.extra")));
        json_object_object_add(request, "foot", json_object_get(foot ? foot : get(stock, "apps.foot.enable")));
        json_object_put(stock);
        FILE *input = tmpfile();
        if (!input || fputs(json_object_to_json_string(request), input) == EOF ||
            fflush(input) == EOF || fseek(input, 0, SEEK_SET))
            system_error("Cannot prepare", "the system plan");
        fflush(stdout);
        run_helper(HANDLER, action, fileno(input));
        fclose(input);
        if (apply && (!old || strcmp(old, contents))) {
            write_atomic(APPLIED, contents);
            if (chmod(APPLIED, 0644) < 0) system_error("Cannot set permissions on", APPLIED);
            sync_dir(STATE);
        }
        if (apply) puts("Profile applied.");
        json_object_put(request);
        json_object_put(previous);
        close(lock);
    }
    json_object_put(options);
    json_object_put(plan);
    return 0;
}
