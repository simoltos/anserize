#include "anser.h"

#include <errno.h>
#include <fcntl.h>
#include <pwd.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/file.h>
#include <sys/wait.h>
#include <unistd.h>

#define PROFILE "/etc/anser/profile.asr"
#define LEGACY_PROFILE "/etc/anser/root.profile.asr"
#define STATE "/var/lib/anser"
#define APPLIED STATE "/applied.asr"
#define HANDLER "/usr/lib/anser/handle-system.py"
#define USER_HANDLER "/usr/lib/anser/handle-user.py"
#define PENDING STATE "/pending-packages.json"
#define ORIGINS STATE "/package-origins.json"
#define PROFILE_PENDING STATE "/profile-pending"

static const char usage[] = "Usage: anser {diff|apply|check|update} [--system|--user] [FILE.asr]\n"
                            "       anser {diff|apply|check|update} --system SYSTEM.asr --user USER.asr\n"
                            "       anser install PACKAGE\n"
                            "       anser stay-awake [toggle|on [DURATION]|off|status]\n"
                            "       anser retry\n"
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

static void dispatch(const char *handler, const char *action, json_object *request)
{
    if (run_json_helper(handler, action, request))
        fatal("%s failed.", handler);
}

static void clear_record(const char *path)
{
    if (unlink(path) == 0)
        sync_dir(STATE);
    else if (errno != ENOENT)
        system_error("Cannot remove", path);
}

static const char *system_profile(void)
{
    if (regular(LEGACY_PROFILE, NULL)) {
        if (!regular(PROFILE, NULL)) return LEGACY_PROFILE;
        /* The old installer kept the original mixed file after splitting it. */
        if (regular(LEGACY_PROFILE ".previous", NULL) &&
            !strcmp(read_file(PROFILE), read_file(LEGACY_PROFILE ".previous")))
            return LEGACY_PROFILE;
    }
    return PROFILE;
}

/* Scoped files from earlier installations kept application roles in the
   machine file. Import them for default operations without editing that file. */
static json_object *system_options(const char *path, const char *contents, bool implicit)
{
    if (implicit && !strcmp(path, LEGACY_PROFILE)) {
        json_object *parts = split_profile(path, contents);
        json_object *options = parse_asr(path, string_at(parts, "root"));
        json_object_put(parts);
        return options;
    }
    return parse_asr(path, contents);
}

static const char *profile_contents(const char *path)
{
    return regular(path, NULL) ? read_file(path) : "";
}

static json_object *package_profile(const char *path, const char *name, const char **contents, const char **updated)
{
    *contents = profile_contents(path);
    json_object *initial = system_options(path, *contents, true);
    check_scope(initial, path, false);
    json_object_put(make_plan(initial, path));
    json_object_put(initial);
    json_object *original = parse_asr(path, *contents);
    *updated = with_package(*contents, original, name);
    json_object_put(original);
    json_object *options = system_options(path, *updated, true);
    check_scope(options, path, false);
    json_object *plan = make_plan(options, path);
    json_object_put(options);
    return plan;
}

static int install_one(const char *name, json_object *pending)
{
    const char *path = system_profile();
    const char *contents, *updated;
    json_object *plan = package_profile(path, name, &contents, &updated);
    if (!get(pending, name)) {
        json_object_object_add(pending, name, json_object_new_boolean(true));
        save_state(PENDING, pending);
    }

    json_object *origins = state_object(ORIGINS);
    if (!get(origins, name)) {
        json_object *installed = package_inventory(NULL);
        json_object_object_add(origins, name, json_object_new_boolean(get(installed, name) != NULL));
        json_object_put(installed);
        save_state(ORIGINS, origins);
    }
    json_object_put(origins);
    json_object *packages = json_object_new_object();
    json_object *wanted = json_object_new_array();
    json_object_array_add(wanted, json_object_new_string(name));
    json_object_object_add(packages, "install", wanted);
    json_object *pins = get(get(plan, "packages"), "rc");
    if (pins)
        json_object_object_add(packages, "rc", json_object_get(pins));
    json_object_put(plan);
    printf("Install package %s\n", name);
    int rc = run_json_helper(HANDLER, "install", packages);
    json_object_put(packages);
    if (rc) {
        fprintf(stderr, "Package request remains pending for %s.\n", name);
        return rc;
    }

    /* A text editor may have saved the profile during package downloads. */
    if (strcmp(contents, profile_contents(path)))
        json_object_put(package_profile(path, name, &contents, &updated));
    if (updated != contents)
        write_atomic(path, updated);
    printf("Recorded %s in %s.\n", name, path);
    json_object_object_del(pending, name);
    if (json_object_object_length(pending))
        save_state(PENDING, pending);
    else
        clear_record(PENDING);
    return 0;
}

static int install_package(const char *name)
{
    if (geteuid())
        fatal("Run anser install as root.");
    if (!package_name(name))
        fatal("Invalid package name %s.", name);
    int lock = lock_state(true);
    json_object *pending = state_object(PENDING);
    int result = install_one(name, pending);
    json_object_put(pending);
    close(lock);
    return result;
}

static int replay_packages(json_object *requests)
{
    int result = 0;
    json_object_object_foreach(requests, name, saved) {
        (void)saved;
        if (!package_name(name))
            fatal("Invalid pending package name in %s.", PENDING);
        /* A later edit can invalidate a request. Finish the other requests independently. */
        fflush(NULL);
        pid_t child = fork();
        if (child < 0)
            system_error("Cannot replay", name);
        if (!child) {
            json_object *pending = state_object(PENDING);
            int rc = install_one(name, pending);
            json_object_put(pending);
            fflush(NULL);
            _exit(rc);
        }
        int status;
        while (waitpid(child, &status, 0) < 0)
            if (errno != EINTR)
                system_error("Cannot wait for", name);
        if (!WIFEXITED(status) || WEXITSTATUS(status))
            result = 1;
    }
    return result;
}

static int personal_profile(const char *action, const char *path)
{
    bool check = !strcmp(action, "check");
    if (geteuid() == 0 && !check)
        fatal("Run the user profile command as its owner.");
    struct passwd *account = getpwuid(geteuid());
    if (!account)
        fatal("Cannot find the current account.");
    bool implicit = !path;
    bool removed = false;
    if (!path) {
        path = strf("%s/.config/anser/profile.asr", account->pw_dir);
        if (!regular(path, NULL)) path = strf("%s/.config/anser/user.profile.asr", account->pw_dir);
        if (!regular(path, NULL)) {
            removed = true;
            const char *marker = strf("%s/.local/state/anser/profile-applied", account->pw_dir);
            if (!regular(marker, NULL)) {
                if (!strcmp(action, "update")) {
                    dispatch(USER_HANDLER, "update", NULL);
                    return 0;
                }
                if (!strcmp(action, "diff"))
                    puts("No personal profile to apply.");
                else if (!strcmp(action, "_user-plan")) puts("null");
                return 0;
            }
        }
    }
    json_object *options = removed ? parse_asr(path, "") : read_asr(path);
    if (implicit && !removed && !access(LEGACY_PROFILE, R_OK) &&
        (!regular(PROFILE, NULL) || (!access(PROFILE, R_OK) && !access(LEGACY_PROFILE ".previous", R_OK))) &&
        !strcmp(system_profile(), LEGACY_PROFILE)) {
        json_object *parts = split_profile(LEGACY_PROFILE, read_file(LEGACY_PROFILE));
        json_object *former = parse_asr(LEGACY_PROFILE, string_at(parts, "user"));
        json_object_object_foreach(former, key, value) {
            if (!get(options, key))
                json_object_object_add(options, key, json_object_get(value));
        }
        json_object_put(former);
        json_object_put(parts);
    }
    json_object *plan = user_plan(options, path);
    json_object_object_add(plan, "profile_removed", json_object_new_boolean(removed));
    if (!strcmp(action, "_user-plan"))
        puts(json_object_to_json_string_ext(plan, JSON_C_TO_STRING_PLAIN));
    else if (check)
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
    if (argc >= 2 && (!strcmp(argv[1], "update") || !strcmp(argv[1], "stay-awake"))) {
        argv[1] = !strcmp(argv[1], "update") ? "/usr/lib/anser/update.py" : "/usr/lib/anser/stay-awake.py";
        execv(argv[1], argv + 1);
        system_error("Cannot start", argv[1]);
    }
    if ((argc == 2 || argc == 3) && !strcmp(argv[1], "_user-plan"))
        return personal_profile("_user-plan", argc == 3 ? argv[2] : NULL);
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
    if (argc < 2 || argc > 6) {
        fputs(usage, stderr);
        return 1;
    }
    const char *action = argv[1];
    bool retry = !strcmp(action, "retry") && argc == 2;
    if (retry && geteuid()) fatal("Run anser retry as root.");
    bool update = !strcmp(action, "_update");
    bool apply = retry || update || !strcmp(action, "apply");
    bool check = !strcmp(action, "check");
    if (!apply && !check && strcmp(action, "diff"))
        fatal("%s", usage);
    bool user = false, system = false;
    const char *supplied = NULL, *personal = NULL;
    if (argc == 6) {
        for (int i = 2; i < argc; i += 2) {
            if (!strcmp(argv[i], "--user") && !personal)
                personal = argv[i+1];
            else if (!strcmp(argv[i], "--system") && !supplied)
                supplied = argv[i+1];
            else
                fatal("%s", usage);
        }
        system = true;
    } else {
        int next = 2;
        if (argc > next && !strcmp(argv[next], "--user")) { user = true; next++; }
        else if (argc > next && !strcmp(argv[next], "--system")) { system = true; next++; }
        if (argc > next + 1) fatal("%s", usage);
        if (argc == next + 1) supplied = argv[next];
    }
    json_object *user_request = NULL;
    if (personal) {
        json_object *opts = read_asr(personal);
        user_request = user_plan(opts, personal);
        json_object_put(opts);
        json_object_object_add(user_request, "profile_removed", json_object_new_boolean(false));
    }
    if (update && geteuid() && personal)
        return personal_profile("update", personal);
    if (update && geteuid() && !system) user = true;
    if (apply && geteuid() && !user && !system) {
        fputs("WARNING: system configuration requires root privileges. Applying the user profile.\n", stderr);
        user = true;
    }
    if (user)
        return personal_profile(update ? "update" : action, supplied);
    const char *path = supplied ? supplied : system_profile();
    int lock = -1;
    if (!check) {
        if (access("/usr/share/omarchy/version", R_OK) != 0 || access(HANDLER, X_OK) != 0)
            fatal("Install the Anser runtime on Omarchy before using %s.", action);
        if (apply && geteuid() != 0)
            fatal("The system operation requires root privileges.");
        lock = lock_state(apply);
    }
    int result = 0;
    json_object *pending = check ? NULL : state_object(PENDING);
    if (apply && !update && !supplied) {
        result = replay_packages(pending);
        json_object_put(pending);
        pending = state_object(PENDING);
    }
    if (retry && !regular(PROFILE_PENDING, NULL)) {
        json_object_put(pending);
        close(lock);
        return result;
    }
    const char *contents = read_file(path);
    json_object *options = system_options(path, contents, !supplied);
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
        json_object_object_add(request, "pending_packages", json_object_get(pending));
        if (apply && !update && !supplied && !regular(PROFILE_PENDING, NULL))
            write_atomic(PROFILE_PENDING, "apply\n");
        if (update) {
            json_object_object_add(request, "user_profile", json_object_get(user_request));
            json_object_object_add(request, "include_users", json_object_new_boolean(!system || personal));
        }
        dispatch(HANDLER, update ? "update" : apply ? "apply" : "diff", request);
        if (apply && (!old || strcmp(old, contents))) {
            write_atomic(APPLIED, contents);
            sync_dir(STATE);
        }
        if (apply && !update && !supplied)
            clear_record(PROFILE_PENDING);
        if (apply && !result) puts("System profile applied.");
        json_object_put(request);
        json_object_put(previous);
        close(lock);
        if (!update && user_request)
            dispatch(HANDLER, apply ? "apply-selected-users" : "diff-selected-users", user_request);
        else if (!update && !system && !supplied && !retry)
            dispatch(HANDLER, apply ? "apply-users" : "diff-users", NULL);
    }
    json_object_put(options);
    json_object_put(plan);
    json_object_put(pending);
    json_object_put(user_request);
    return result;
}
