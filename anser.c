#include "anser.h"

#include <errno.h>
#include <fcntl.h>
#include <pwd.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/file.h>
#include <unistd.h>

#define PROFILE "/etc/anser/root.profile.asr"
#define STATE "/var/lib/anser"
#define APPLIED STATE "/applied.asr"
#define HANDLER "/usr/lib/anser/handle-system.py"
#define USER_HANDLER "/usr/lib/anser/handle-user.py"
#define PENDING STATE "/pending-packages.json"
#define ORIGINS STATE "/package-origins.json"

static const char usage[] = "Usage: anser {diff|apply|check} [--system|--user] [FILE.asr]\n"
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
    json_object_object_foreach(base, key, original) {
        if (personal_option(key))
            continue;
        json_object *before = get(get(previous, key), "value");
        json_object *after = get(get(next, key), "value");
        if (!before) before = original;
        if (!after) after = original;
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
    check_scope(options, PROFILE, false);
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
    check_scope(options, PROFILE, false);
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

static void dispatch(const char *handler, const char *action, json_object *request)
{
    FILE *input = tmpfile();
    if (!input || fputs(json_object_to_json_string(request), input) == EOF ||
        fflush(input) == EOF || fseek(input, 0, SEEK_SET))
        system_error("Cannot prepare", "the configuration plan");
    fflush(stdout);
    run_helper(handler, action, fileno(input));
    fclose(input);
}

static int personal_profile(const char *action, const char *path)
{
    bool check = !strcmp(action, "check");
    if (geteuid() == 0 && !check)
        fatal("Run the user profile command as its owner.");
    struct passwd *account = getpwuid(geteuid());
    if (!account)
        fatal("Cannot find the current account.");
    if (!path) {
        path = strf("%s/.config/anser/user.profile.asr", account->pw_dir);
        if (!regular(path, NULL))
            return 0;
    }
    json_object *options = read_asr(path);
    json_object *plan = user_plan(options, path);
    if (check)
        puts("The user profile is valid.");
    else
        dispatch(USER_HANDLER, action, plan);
    json_object_put(plan);
    json_object_put(options);
    return 0;
}

int main(int argc, char **argv)
{
    atexit(free_strings);
    if (argc >= 2 && !strcmp(argv[1], "_packages"))
        return package_command(argc - 2, argv + 2);
    if (argc == 3 && !strcmp(argv[1], "_split")) {
        json_object *profiles = split_profile(argv[2], read_file(argv[2]));
        puts(json_object_to_json_string_ext(profiles, JSON_C_TO_STRING_PLAIN));
        json_object_put(profiles);
        return 0;
    }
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
    if (argc < 2 || argc > 4) {
        fputs(usage, stderr);
        return 1;
    }
    const char *action = argv[1];
    bool apply = !strcmp(action, "apply");
    bool check = !strcmp(action, "check");
    if (!apply && !check && strcmp(action, "diff"))
        fatal("%s", usage);
    int next = 2;
    bool user = false, system = false;
    if (argc > next && !strcmp(argv[next], "--user")) {
        user = true;
        next++;
    } else if (argc > next && !strcmp(argv[next], "--system")) {
        system = true;
        next++;
    }
    if (argc > next + 1)
        fatal("%s", usage);
    const char *supplied = argc == next + 1 ? argv[next] : NULL;
    if (apply && geteuid() && !user && !system) {
        fputs("WARNING: system configuration requires root privileges. Applying the user profile.\n", stderr);
        user = true;
    }
    if (user)
        return personal_profile(action, supplied);
    const char *path = supplied ? supplied : PROFILE;
    int lock = -1;
    if (!check) {
        if (access("/usr/share/omarchy/version", R_OK) != 0 || access(HANDLER, X_OK) != 0)
            fatal("Install the Anser runtime on Omarchy before using %s.", action);
        if (apply && geteuid() != 0)
            fatal("Run anser apply as root.");
        lock = lock_state(apply);
    }
    if (apply && !supplied) {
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
    check_scope(options, path, false);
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
        dispatch(HANDLER, action, request);
        if (apply && (!old || strcmp(old, contents))) {
            write_atomic(APPLIED, contents);
            if (chmod(APPLIED, 0644) < 0) system_error("Cannot set permissions on", APPLIED);
            sync_dir(STATE);
        }
        if (apply) puts("System profile applied.");
        json_object_put(request);
        json_object_put(previous);
        close(lock);
        if (!system && !supplied)
            dispatch(HANDLER, apply ? "apply-users" : "diff-users", NULL);
    }
    json_object_put(options);
    json_object_put(plan);
    return 0;
}
