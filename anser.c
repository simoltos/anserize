#include "anser.h"

#include <errno.h>
#include <fcntl.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/file.h>
#include <unistd.h>

#define PROFILE "/etc/anser/root.profile.asr"
#define STATE "/var/lib/anser"
#define APPLIED STATE "/applied.asr"
#define HANDLER "/usr/lib/anser/handle-system.py"
#define PENDING STATE "/pending-packages.json"
#define ORIGINS STATE "/package-origins.json"

static const char usage[] = "Usage: anser {diff|apply|check} [FILE.asr]\n"
                            "       anser install PACKAGE\n"
                            "       anser defaults\n";

static int lock_state(bool write)
{
    int lock = open(STATE, O_DIRECTORY | O_RDONLY | O_NOFOLLOW | O_CLOEXEC);
    if (lock < 0 || flock(lock, write ? LOCK_EX : LOCK_SH) < 0)
        system_error("Cannot lock", STATE);
    return lock;
}

static json_object *state_object(const char *path)
{
    if (!regular(path, NULL))
        return json_object_new_object();
    json_object *state = parse_json(read_file(path));
    if (!json_object_is_type(state, json_type_object))
        fatal("Invalid state in %s.", path);
    return state;
}

static void save_state(const char *path, json_object *state)
{
    write_atomic(path, json_object_to_json_string_ext(state, JSON_C_TO_STRING_PLAIN));
    if (chmod(path, 0644) < 0)
        system_error("Cannot set permissions on", path);
}

static void show_changes(json_object *previous, json_object *next)
{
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
        if (!json_object_equal(before, after))
            printf("%s: %s -> %s\n", key, before ? json_object_to_json_string(before) : "inherited",
                   after ? json_object_to_json_string(after) : "inherited");
    }
    json_object_put(base);
}

static int install_one(const char *name, json_object *pending)
{
    const char *contents = read_file(PROFILE);
    json_object *options = parse_asr(PROFILE, contents);
    json_object_put(make_plan(options, PROFILE));
    const char *updated = with_package(contents, options, name);
    json_object_put(options);
    json_object *next = parse_asr(PROFILE, updated);
    json_object_put(make_plan(next, PROFILE));
    json_object_put(next);

    json_object *origins = state_object(ORIGINS);
    if (!get(origins, name)) {
        json_object *installed = package_inventory(NULL);
        json_object_object_add(origins, name, json_object_new_boolean(get(installed, name) != NULL));
        json_object_put(installed);
        save_state(ORIGINS, origins);
    }
    json_object_put(origins);
    json_object *request = json_object_new_object(), *target = json_object_new_array();
    json_object_array_add(target, json_object_new_string(name));
    json_object_object_add(request, "install", target);
    printf("Install package %s\n", name);
    fflush(stdout);
    int rc = reconcile_packages(request, NULL, false, false);
    json_object_put(request);
    if (rc) {
        fprintf(stderr, "Package request remains pending for %s.\n", name);
        return rc;
    }
    if (updated != contents) {
        write_atomic(PROFILE, updated);
        if (chmod(PROFILE, 0644) < 0)
            system_error("Cannot set permissions on", PROFILE);
    }
    printf("Recorded %s in %s.\n", name, PROFILE);
    json_object_object_del(pending, name);
    save_state(PENDING, pending);
    return 0;
}

static int install_package(const char *name)
{
    if (geteuid())
        fatal("Run anser install as root.");
    if (!package_name(name))
        fatal("Invalid package name %s.", name);
    int lock = lock_state(true);
    /* A rejected profile must not create an outstanding install request. */
    const char *contents = read_file(PROFILE);
    json_object *options = parse_asr(PROFILE, contents);
    json_object_put(make_plan(options, PROFILE));
    json_object *candidate = parse_asr(PROFILE, with_package(contents, options, name));
    json_object_put(make_plan(candidate, PROFILE));
    json_object_put(candidate);
    json_object_put(options);
    json_object *pending = state_object(PENDING);
    if (!get(pending, name)) {
        json_object_object_add(pending, name, json_object_new_boolean(true));
        save_state(PENDING, pending);
    }
    int result = install_one(name, pending);
    json_object_put(pending);
    close(lock);
    return result;
}

int main(int argc, char **argv)
{
    atexit(free_strings);
    if (argc >= 2 && !strcmp(argv[1], "_packages"))
        return package_command(argc - 2, argv + 2);
    if (argc == 3 && !strcmp(argv[1], "install"))
        return install_package(argv[2]);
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
        lock = lock_state(apply);
    }
    if (apply && argc == 2) {
        json_object *pending = state_object(PENDING);
        json_object_object_foreach(pending, name, saved) {
            (void)saved;
            if (!package_name(name))
                fatal("Invalid pending package name %s.", name);
            install_one(name, pending);
        }
        json_object_put(pending);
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
        show_changes(previous, options);
        json_object *request = json_object_new_object();
        json_object_object_add(request, "plan", json_object_get(plan));
        json_object_object_add(request, "previous", previous ? make_plan(previous, APPLIED) : NULL);
        json_object *stock = defaults();
        json_object *explicit = get(get(options, "packages.install"), "value");
        json_object_object_add(request, "requested_packages",
                               json_object_get(explicit ? explicit : get(stock, "packages.install")));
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
