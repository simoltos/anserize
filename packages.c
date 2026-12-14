#include "anser.h"

#include <alpm.h>
#include <dirent.h>
#include <errno.h>
#include <fcntl.h>
#include <ftw.h>
#include <inttypes.h>
#include <sched.h>
#include <signal.h>
#include <stdlib.h>
#include <string.h>
#include <sys/file.h>
#include <sys/mount.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>

#define CONFIG "/etc/pacman.conf"
#define RECOVERY "/var/lib/anser/interrupted-transaction.json"
#define OWNED_LOCK ".anser-db.lck"

struct package_config {
    json_object *sections;
    json_object *options;
    const char *root;
    const char *dbpath;
};

struct transaction {
    alpm_handle_t *handle;
    json_object *options;
    enum { LIVE, IMAGE, FETCH, CANDIDATE } mode;
    bool committing;
    bool commit_failed;
    json_object *live_plan;
    bool journaled;
    bool show_events;
    time_t progress_second;
    const char *staged_catalogs;
    const char *active_catalogs;
};

static size_t count(json_object *array)
{
    return array ? json_object_array_length(array) : 0;
}

static void check_alpm(alpm_handle_t *handle, int rc, const char *action)
{
    if (rc < 0)
        fatal("%s: %s", action, alpm_strerror(alpm_errno(handle)));
}

static json_object *config_section(json_object *sections, const char *name)
{
    json_object *section = json_object_new_object();
    json_object_object_add(sections, name, section);
    return section;
}

static const char *option(json_object *options, const char *name)
{
    json_object *values = get(options, name);
    return count(values) ? json_object_get_string(json_object_array_get_idx(values, 0)) : NULL;
}

static struct package_config read_config(const char *path)
{
    int channel[2];
    if (pipe2(channel, O_CLOEXEC) < 0)
        system_error("Cannot open a pipe for", "pacman-conf");
    pid_t pid = fork();
    if (pid < 0)
        system_error("Cannot start", "pacman-conf");
    if (!pid) {
        if (dup2(channel[1], STDOUT_FILENO) < 0)
            _exit(126);
        execl("/usr/bin/pacman-conf", "pacman-conf", "--config", path, (char *)NULL);
        _exit(127);
    }
    close(channel[1]);
    FILE *stream = fdopen(channel[0], "r");
    if (!stream)
        system_error("Cannot read", "pacman-conf");
    char *text = read_stream(stream, path);
    fclose(stream);
    int status;
    while (waitpid(pid, &status, 0) < 0)
        if (errno != EINTR)
            system_error("Cannot wait for", "pacman-conf");
    if (!WIFEXITED(status) || WEXITSTATUS(status))
        fatal("Cannot read package configuration %s.", path);

    json_object *sections = json_object_new_object(), *section = NULL;
    char *cursor = text, *line;
    while ((line = strsep(&cursor, "\n"))) {
        size_t length = strlen(line);
        if (!length)
            continue;
        if (line[0] == '[' && line[length - 1] == ']') {
            line[length - 1] = '\0';
            section = config_section(sections, line + 1);
            continue;
        }
        if (!section)
            fatal("Missing section in package configuration %s.", path);
        char *value = strstr(line, " = ");
        if (value) {
            *value = '\0';
            value += 3;
        }
        json_object *values = get(section, line);
        if (!values) {
            values = json_object_new_array();
            json_object_object_add(section, line, values);
        }
        if (value)
            json_object_array_add(values, json_object_new_string(value));
    }
    json_object *options = get(sections, "options");
    const char *root = option(options, "RootDir");
    const char *dbpath = option(options, "DBPath");
    if (!root || !dbpath)
        fatal("Missing RootDir or DBPath in %s.", path);
    return (struct package_config){sections, options, strf("%s", root), strf("%s", dbpath)};
}

static int signatures(json_object *values, int inherited)
{
    if (!values)
        return inherited;
    int level = inherited;
    for (size_t i = 0; i < count(values); i++) {
        const char *rule = json_object_get_string(json_object_array_get_idx(values, i));
        bool pkg = strncmp(rule, "Database", 8) != 0;
        bool db = strncmp(rule, "Package", 7) != 0;
        if (!pkg) rule += 8;
        if (!db) rule += 7;
        int check = (pkg ? ALPM_SIG_PACKAGE : 0) | (db ? ALPM_SIG_DATABASE : 0);
        int optional = (pkg ? ALPM_SIG_PACKAGE_OPTIONAL : 0) | (db ? ALPM_SIG_DATABASE_OPTIONAL : 0);
        int trust = (pkg ? ALPM_SIG_PACKAGE_MARGINAL_OK | ALPM_SIG_PACKAGE_UNKNOWN_OK : 0) |
                    (db ? ALPM_SIG_DATABASE_MARGINAL_OK | ALPM_SIG_DATABASE_UNKNOWN_OK : 0);
        if (!strcmp(rule, "Required")) level = (level | check) & ~optional;
        else if (!strcmp(rule, "Optional")) level |= check | optional;
        else if (!strcmp(rule, "Never")) level &= ~(check | optional);
        else if (!strcmp(rule, "TrustedOnly")) level &= ~trust;
        else if (!strcmp(rule, "TrustAll")) level |= trust;
        else fatal("Unknown package signature directive %s.", rule);
    }
    return level;
}

static int usage_bits(json_object *values)
{
    if (!values)
        return ALPM_DB_USAGE_ALL;
    int usage = 0;
    for (size_t i = 0; i < count(values); i++) {
        const char *name = json_object_get_string(json_object_array_get_idx(values, i));
        if (!strcmp(name, "All")) return ALPM_DB_USAGE_ALL;
        if (!strcmp(name, "Sync")) usage |= ALPM_DB_USAGE_SYNC;
        if (!strcmp(name, "Search")) usage |= ALPM_DB_USAGE_SEARCH;
        if (!strcmp(name, "Install")) usage |= ALPM_DB_USAGE_INSTALL;
        if (!strcmp(name, "Upgrade")) usage |= ALPM_DB_USAGE_UPGRADE;
    }
    return usage;
}

static void records(alpm_handle_t *handle, json_object *options, const char *key,
                    int (*add)(alpm_handle_t *, const char *))
{
    json_object *values = get(options, key);
    for (size_t i = 0; i < count(values); i++)
        check_alpm(handle, add(handle, json_object_get_string(json_object_array_get_idx(values, i))), key);
}

static void log_message(void *ctx, alpm_loglevel_t level, const char *format, va_list args)
{
    struct transaction *transaction = ctx;
    if (level & (ALPM_LOG_ERROR | ALPM_LOG_WARNING))
        vfprintf(stderr, format, args);
    if ((level & ALPM_LOG_ERROR) && transaction->committing)
        transaction->commit_failed = true;
}

static void event(void *ctx, alpm_event_t *event)
{
    struct transaction *worker = ctx;
    /* A mirror can report an error before a later mirror succeeds. Only latch
       execution errors once libalpm starts hooks or file changes. */
    if (event->type == ALPM_EVENT_TRANSACTION_START || event->type == ALPM_EVENT_HOOK_START)
        worker->committing = true;
    if ((event->type == ALPM_EVENT_TRANSACTION_START || event->type == ALPM_EVENT_HOOK_RUN_START)
            && worker->live_plan && !worker->journaled) {
        write_atomic(RECOVERY, json_object_to_json_string_ext(worker->live_plan, JSON_C_TO_STRING_PLAIN));
        worker->journaled = true;
    }
    if (event->type == ALPM_EVENT_SCRIPTLET_INFO)
        fputs(event->scriptlet_info.line, stderr);
    if (!worker->show_events)
        return;
    if (event->type == ALPM_EVENT_HOOK_RUN_START) {
        const alpm_event_hook_run_t *hook = &event->hook_run;
        fprintf(stderr, "(%zu/%zu) %s\n", hook->position, hook->total, hook->desc ? hook->desc : hook->name);
    } else if (event->type == ALPM_EVENT_PACKAGE_OPERATION_START) {
        const alpm_event_package_operation_t *op = &event->package_operation;
        const char *verb;
        switch (op->operation) {
            case ALPM_PACKAGE_INSTALL: verb = "Installing"; break;
            case ALPM_PACKAGE_UPGRADE: verb = "Upgrading"; break;
            case ALPM_PACKAGE_REINSTALL: verb = "Reinstalling"; break;
            case ALPM_PACKAGE_DOWNGRADE: verb = "Downgrading"; break;
            case ALPM_PACKAGE_REMOVE: verb = "Removing"; break;
            default: return;
        }
        alpm_pkg_t *pkg = op->newpkg ? op->newpkg : op->oldpkg;
        fprintf(stderr, "%s %s %s\n", verb, alpm_pkg_get_name(pkg), alpm_pkg_get_version(pkg));
    }
}

static void download(void *ctx, const char *filename, alpm_download_event_type_t event, void *data)
{
    struct transaction *worker = ctx;
    if (event == ALPM_DOWNLOAD_INIT) {
        fprintf(stderr, "Retrieving %s\n", filename);
    } else if (event == ALPM_DOWNLOAD_PROGRESS) {
        const alpm_download_event_progress_t *progress = data;
        struct timespec now;
        if (clock_gettime(CLOCK_MONOTONIC, &now) == 0 && worker->progress_second != now.tv_sec) {
            fprintf(stderr, "%s: %" PRIdMAX " bytes", filename, (intmax_t)progress->downloaded);
            if (progress->total > 0)
                fprintf(stderr, " of %" PRIdMAX, (intmax_t)progress->total);
            fputc('\n', stderr);
            worker->progress_second = now.tv_sec;
        }
    } else if (event == ALPM_DOWNLOAD_RETRY) {
        fprintf(stderr, "Retrying %s\n", filename);
    } else if (event == ALPM_DOWNLOAD_COMPLETED) {
        const alpm_download_event_completed_t *result = data;
        if (!result->result)
            fprintf(stderr, "Retrieved %s (%" PRIdMAX " bytes)\n", filename, (intmax_t)result->total);
        else if (result->result == 1)
            fprintf(stderr, "%s is up to date\n", filename);
    }
}

static void question(void *ctx, alpm_question_t *question)
{
    (void)ctx;
    /* Select the first provider in repository order; keep requested packages and trust settings. */
    question->any.answer = 0;
    if (question->type == ALPM_QUESTION_CORRUPTED_PKG)
        question->corrupted.remove = 1;
}

static alpm_db_t *register_repo(alpm_handle_t *handle, const char *name, json_object *repo, int sig)
{
    alpm_db_t *db = alpm_register_syncdb(handle, name, signatures(get(repo, "SigLevel"), sig));
    check_alpm(handle, db ? 0 : -1, "Register repository");
    check_alpm(handle, alpm_db_set_usage(db, usage_bits(get(repo, "Usage"))), "Set repository usage");
    json_object *servers = get(repo, "Server");
    for (size_t i = 0; i < count(servers); i++)
        check_alpm(handle, alpm_db_add_server(db, json_object_get_string(json_object_array_get_idx(servers, i))),
                   "Add a repository mirror");
    json_object *caches = get(repo, "CacheServer");
    for (size_t i = 0; i < count(caches); i++)
        check_alpm(handle, alpm_db_add_cache_server(db, json_object_get_string(json_object_array_get_idx(caches, i))),
                   "Add a package cache server");
    return db;
}

static alpm_handle_t *open_database(struct package_config settings, const char *dbpath, bool repos,
                                    struct transaction *transaction)
{
    if (!strcmp(dbpath, settings.dbpath) && !regular(strf("%s/local/ALPM_DB_VERSION", dbpath), NULL))
        fatal("Cannot read the installed package database at %s: missing database version.", dbpath);
    alpm_errno_t error;
    alpm_handle_t *handle = alpm_initialize(settings.root, dbpath, &error);
    if (!handle)
        fatal("Cannot read the installed package database at %s: %s", dbpath, alpm_strerror(error));
    check_alpm(handle, alpm_db_get_valid(alpm_get_localdb(handle)), "Cannot read the installed package database");
    if (!repos)
        return handle;
    json_object *options = settings.options;
    transaction->handle = handle;
    transaction->options = options;
    check_alpm(handle, alpm_option_set_logcb(handle, log_message, transaction), "Set package logger");
    check_alpm(handle, alpm_option_set_eventcb(handle, event, transaction), "Set package event handler");
    if (transaction->show_events)
        check_alpm(handle, alpm_option_set_dlcb(handle, download, transaction), "Set download callback");
    check_alpm(handle, alpm_option_set_questioncb(handle, question, transaction), "Set package policy");
    if (option(options, "XferCommand"))
        fatal("The configured external package downloader is unsupported.");
    check_alpm(handle, alpm_option_set_gpgdir(handle, option(options, "GPGDir")), "Set GPGDir");
    check_alpm(handle, alpm_option_set_logfile(handle, option(options, "LogFile")), "Set LogFile");
    records(handle, options, "CacheDir", alpm_option_add_cachedir);
    records(handle, options, "HookDir", alpm_option_add_hookdir);
    records(handle, options, "Architecture", alpm_option_add_architecture);
    records(handle, options, "NoUpgrade", alpm_option_add_noupgrade);
    records(handle, options, "NoExtract", alpm_option_add_noextract);
    records(handle, options, "IgnorePkg", alpm_option_add_ignorepkg);
    records(handle, options, "IgnoreGroup", alpm_option_add_ignoregroup);
    check_alpm(handle, alpm_option_set_checkspace(handle, get(options, "CheckSpace") != NULL), "Set CheckSpace");
    if (option(options, "DownloadUser"))
        check_alpm(handle, alpm_option_set_sandboxuser(handle, option(options, "DownloadUser")), "Set DownloadUser");
    if (get(options, "DisableDownloadTimeout"))
        check_alpm(handle, alpm_option_set_disable_dl_timeout(handle, 1), "Set DisableDownloadTimeout");
    if (get(options, "DisableSandbox") || get(options, "DisableSandboxFilesystem"))
        check_alpm(handle, alpm_option_set_disable_sandbox_filesystem(handle, 1), "Set DisableSandboxFilesystem");
    if (get(options, "DisableSandbox") || get(options, "DisableSandboxSyscalls"))
        check_alpm(handle, alpm_option_set_disable_sandbox_syscalls(handle, 1), "Set DisableSandboxSyscalls");
    if (option(options, "ParallelDownloads"))
        check_alpm(handle, alpm_option_set_parallel_downloads(handle,
                   (unsigned)strtoul(option(options, "ParallelDownloads"), NULL, 10)), "Set ParallelDownloads");
    int sig = signatures(get(options, "SigLevel"), ALPM_SIG_PACKAGE | ALPM_SIG_DATABASE | ALPM_SIG_DATABASE_OPTIONAL);
    check_alpm(handle, alpm_option_set_default_siglevel(handle, sig), "Set SigLevel");
    json_object_object_foreach(settings.sections, name, repo) {
        if (strcmp(name, "options"))
            register_repo(handle, name, repo, sig);
    }
    return handle;
}

static bool complete_record(alpm_handle_t *handle, alpm_pkg_t *package)
{
    const char *entry = strf("%s/local/%s-%s", alpm_option_get_dbpath(handle),
                            alpm_pkg_get_name(package), alpm_pkg_get_version(package));
    const char *desc = strf("%s/desc", entry), *files = strf("%s/files", entry);
    return regular(desc, NULL) && regular(files, NULL) &&
           faccessat(AT_FDCWD, desc, R_OK, AT_EACCESS) == 0 &&
           faccessat(AT_FDCWD, files, R_OK, AT_EACCESS) == 0;
}

static alpm_list_t *installed_packages(alpm_handle_t *handle)
{
    alpm_db_t *local = alpm_get_localdb(handle);
    alpm_list_t *packages = alpm_db_get_pkgcache(local);
    if (!packages && alpm_errno(handle) != ALPM_ERR_OK)
        check_alpm(handle, -1, "Cannot read the installed package database");
    /* libalpm can skip a damaged entry and still return the other packages. */
    const char *path = strf("%s/local", alpm_option_get_dbpath(handle));
    DIR *dir = opendir(path);
    if (!dir)
        system_error("Cannot open the local package database", path);
    size_t entries = 0;
    for (;;) {
        errno = 0;
        struct dirent *entry = readdir(dir);
        if (!entry) {
            if (errno) system_error("Cannot read the local package database", path);
            break;
        }
        if (entry->d_name[0] == '.' || !strcmp(entry->d_name, "ALPM_DB_VERSION"))
            continue;
        struct stat st;
        if (fstatat(dirfd(dir), entry->d_name, &st, AT_SYMLINK_NOFOLLOW) < 0)
            system_error("Cannot inspect the local package database", path);
        if (S_ISDIR(st.st_mode)) entries++;
    }
    closedir(dir);
    if (entries != alpm_list_count(packages))
        fatal("Incomplete installed package database at %s.", path);
    for (alpm_list_t *i = packages; i; i = i->next)
        if (!complete_record(handle, i->data))
            fatal("Incomplete or unreadable package database record for %s.", alpm_pkg_get_name(i->data));
    return packages;
}

static void protect_pins(alpm_handle_t *handle, json_object *pins)
{
    if (!pins)
        return;
    json_object_object_foreach(pins, name, pin) {
        (void)pin;
        /* A pinned archive can be added explicitly. A sync repo must never replace it by name. */
        check_alpm(handle, alpm_option_add_ignorepkg(handle, name), "Protect pinned package");
    }
}

static char *manifest_digest(alpm_handle_t *handle, alpm_pkg_t *pkg)
{
    const char *path = strf("%s/local/%s-%s/mtree", alpm_option_get_dbpath(handle),
                            alpm_pkg_get_name(pkg), alpm_pkg_get_version(pkg));
    if (!regular(path, NULL))
        return NULL;
    char *digest = alpm_compute_sha256sum(path);
    if (!digest)
        fatal("Cannot verify installed package manifest %s.", path);
    return digest;
}

json_object *package_inventory(const char *config)
{
    struct package_config settings = read_config(config ? config : CONFIG);
    alpm_handle_t *handle = open_database(settings, settings.dbpath, false, NULL);
    json_object *result = json_object_new_object();
    for (alpm_list_t *item = installed_packages(handle); item; item = item->next) {
        alpm_pkg_t *pkg = item->data;
        put_string(result, alpm_pkg_get_name(pkg), alpm_pkg_get_version(pkg));
    }
    alpm_release(handle);
    json_object_put(settings.sections);
    return result;
}

static alpm_pkg_t *repo_package(alpm_handle_t *handle, const char *name)
{
    for (alpm_list_t *item = alpm_get_syncdbs(handle); item; item = item->next) {
        alpm_db_t *db = item->data;
        int usage = 0;
        alpm_db_get_usage(db, &usage);
        if (!(usage & ALPM_DB_USAGE_INSTALL))
            continue;
        alpm_pkg_t *pkg = alpm_db_get_pkg(db, name);
        if (pkg)
            return pkg;
    }
    return NULL;
}

static bool contains(json_object *items, const char *name)
{
    for (size_t i = 0; i < count(items); i++)
        if (!strcmp(name, json_object_get_string(json_object_array_get_idx(items, i))))
            return true;
    return false;
}

static volatile sig_atomic_t cancelled;
static const int stop_signals[] = {SIGHUP, SIGINT, SIGTERM};

static void cancel_transaction(int signo)
{
    cancelled = signo;
}

static void watch_transaction_signals(void)
{
    struct sigaction action = {.sa_handler = cancel_transaction, .sa_flags = SA_RESTART};
    sigemptyset(&action.sa_mask);
    for (size_t i = 0; i < sizeof stop_signals / sizeof *stop_signals; i++)
        if (sigaction(stop_signals[i], &action, NULL) < 0)
            system_error("Cannot protect package transaction", "signal handler");
}

/* The directory flock serializes Anser owners and dies with the worker.
   The hard link pins the exact inode even across a crash or a reboot. */
static int guard_database(alpm_handle_t *handle)
{
    const char *path = alpm_option_get_dbpath(handle);
    int dir = open(path, O_RDONLY | O_DIRECTORY | O_CLOEXEC);
    if (dir < 0)
        system_error("Cannot open", path);
    for (unsigned attempt = 0; flock(dir, LOCK_EX | LOCK_NB) < 0; attempt++) {
        if (errno != EWOULDBLOCK || attempt == 5 || cancelled)
            system_error("Cannot acquire the Anser transaction guard at", path);
        usleep(100000U << attempt);
    }
    if (regular(RECOVERY, NULL))
        fatal("A live package transaction was interrupted. Verify the recovery record at %s.", RECOVERY);
    struct stat owned, current;
    if (fstatat(dir, OWNED_LOCK, &owned, AT_SYMLINK_NOFOLLOW) == 0) {
        if (!S_ISREG(owned.st_mode) || owned.st_uid != 0)
            fatal("Unexpected Anser lock record in %s.", path);
        const char *lock = alpm_option_get_lockfile(handle);
        if (lstat(lock, &current) == 0) {
            if (current.st_dev == owned.st_dev && current.st_ino == owned.st_ino) {
                if (unlink(lock) < 0)
                    system_error("Cannot release abandoned Anser lock", lock);
                fprintf(stderr, "Released the abandoned Anser lock at %s.\n", lock);
            }
        } else if (errno != ENOENT) {
            system_error("Cannot inspect", lock);
        }
        if (unlinkat(dir, OWNED_LOCK, 0) < 0)
            system_error("Cannot clear the Anser lock record in", path);
    } else if (errno != ENOENT) {
        system_error("Cannot inspect the Anser lock record in", path);
    }
    return dir;
}

static int lock_transaction(alpm_handle_t *handle, int flags)
{
    for (unsigned attempt = 0;; attempt++) {
        if (alpm_trans_init(handle, flags) == 0)
            return 0;
        if (alpm_errno(handle) != ALPM_ERR_HANDLE_LOCK || attempt == 5 || cancelled)
            return -1;
        usleep(100000U << attempt);
    }
}

static void report_transaction_error(alpm_errno_t error, alpm_list_t *details)
{
    for (alpm_list_t *item = details; item; item = item->next) {
        if (error == ALPM_ERR_UNSATISFIED_DEPS) {
            alpm_depmissing_t *miss = item->data;
            char *dependency = alpm_dep_compute_string(miss->depend);
            fprintf(stderr, "%s requires %s.\n", miss->target, dependency);
            free(dependency);
            alpm_depmissing_free(miss);
        } else if (error == ALPM_ERR_CONFLICTING_DEPS) {
            alpm_conflict_t *conflict = item->data;
            fprintf(stderr, "%s conflicts with %s.\n", alpm_pkg_get_name(conflict->package1),
                    alpm_pkg_get_name(conflict->package2));
            alpm_conflict_free(conflict);
        } else if (error == ALPM_ERR_FILE_CONFLICTS) {
            alpm_fileconflict_t *conflict = item->data;
            fprintf(stderr, "%s conflicts with %s.\n", conflict->target, conflict->file);
            alpm_fileconflict_free(conflict);
        } else if (error == ALPM_ERR_PKG_INVALID || error == ALPM_ERR_PKG_INVALID_SIG ||
                   error == ALPM_ERR_PKG_INVALID_CHECKSUM || error == ALPM_ERR_PKG_INVALID_ARCH) {
            fprintf(stderr, "Rejected package %s.\n", (char *)item->data);
            free(item->data);
        }
    }
    alpm_list_free(details);
    fprintf(stderr, "Package transaction: %s.\n", alpm_strerror(error));
}

static bool run_system(const char *path, char *const argv[])
{
    fflush(NULL);
    pid_t pid = fork();
    if (pid < 0)
        system_error("Cannot start", path);
    if (!pid) {
        /* sudo drops the desktop environment. The snapshot command needs
           the installed translation catalog even outside a login session. */
        if (setenv("OMARCHY_PATH", "/usr/share/omarchy", 1) != 0)
            _exit(126);
        execv(path, argv);
        _exit(127);
    }
    int status;
    while (waitpid(pid, &status, 0) < 0)
        if (errno != EINTR)
            system_error("Cannot wait for", path);
    return WIFEXITED(status) && WEXITSTATUS(status) == 0;
}

static bool reboot_package(alpm_pkg_t *pkg)
{
    const char *name = alpm_pkg_get_name(pkg);
    /* A sync package has no file list until libalpm loads its archive. */
    return !strcmp(name, "linux") || !strcmp(name, "linux-lts") ||
           !strcmp(name, "linux-omarchy") || !strcmp(name, "linux-zen") ||
           !strcmp(name, "linux-hardened") || !strcmp(name, "intel-ucode") ||
           !strcmp(name, "amd-ucode");
}

enum result { SUCCESS, RETRY, STOP };

/* Bind the rehearsal to the exact package names, archives and versions selected
   under the live lock. Repository order and dependency resolution must agree. */
static json_object *transaction_plan(alpm_handle_t *handle)
{
    json_object *plan = json_object_new_object();
    json_object *add = json_object_new_object(), *remove = json_object_new_object();
    json_object_object_add(plan, "add", add);
    json_object_object_add(plan, "remove", remove);
    for (alpm_list_t *i = alpm_trans_get_add(handle); i; i = i->next) {
        alpm_pkg_t *pkg = i->data;
        json_object *item = json_object_new_object();
        put_string(item, "version", alpm_pkg_get_version(pkg));
        if (alpm_pkg_get_origin(pkg) == ALPM_PKG_FROM_SYNCDB) {
            put_string(item, "repository", alpm_db_get_name(alpm_pkg_get_db(pkg)));
            put_string(item, "archive", alpm_pkg_get_filename(pkg));
            const char *sha = alpm_pkg_get_sha256sum(pkg);
            if (sha) put_string(item, "sha256", sha);
        }
        json_object_object_add(add, alpm_pkg_get_name(pkg), item);
    }
    for (alpm_list_t *i = alpm_trans_get_remove(handle); i; i = i->next)
        put_string(remove, alpm_pkg_get_name(i->data), alpm_pkg_get_version(i->data));
    return plan;
}

static json_object *foreign_programs(alpm_handle_t *handle, json_object *plan)
{
    json_object *paths = json_object_new_array();
    for (alpm_list_t *i = installed_packages(handle); i; i = i->next) {
        alpm_pkg_t *pkg = i->data;
        const char *name = alpm_pkg_get_name(pkg);
        if (get(get(plan, "add"), name) || get(get(plan, "remove"), name) || repo_package(handle, name))
            continue;
        alpm_filelist_t *files = alpm_pkg_get_files(pkg);
        for (size_t j = 0; j < files->count; j++) {
            const alpm_file_t *file = &files->files[j];
            if (!strncmp(file->name, "usr/bin/", 8) && !ends_with(file->name, "/"))
                json_object_array_add(paths, json_object_new_string(strf("/%s", file->name)));
        }
    }
    return paths;
}

static bool check_candidate(struct transaction *worker, json_object *packages, json_object *plan,
                            bool full, bool changed_libraries)
{
    json_object *request = json_object_new_object();
    json_object_object_add(request, "packages", json_object_get(packages));
    json_object_object_add(request, "plan", json_object_get(plan));
    json_object_object_add(request, "full", json_object_new_boolean(full));
    json_object_object_add(request, "programs", changed_libraries ? foreign_programs(worker->handle, plan)
                                                                 : json_object_new_array());
    put_string(request, "root", alpm_option_get_root(worker->handle));
    put_string(request, "database", alpm_option_get_dbpath(worker->handle));
    json_object_object_add(request, "caches", json_object_get(get(worker->options, "CacheDir")));
    int status = run_json_helper("/usr/lib/anser/preflight.py", "check", request);
    json_object_put(request);
    return status == 0;
}

static enum result transact(struct transaction *worker, json_object *packages, bool full, bool last_attempt,
                            json_object *expected)
{
    alpm_handle_t *handle = worker->handle;
    alpm_db_t *local = alpm_get_localdb(handle);
    json_object *wanted = get(packages, "install"), *removed = get(packages, "remove");
    json_object *pinned = get(packages, "pinned_files");
    int flags = count(pinned) ? 0 : ALPM_TRANS_FLAG_NEEDED;
    if (worker->mode == FETCH)
        flags |= ALPM_TRANS_FLAG_DOWNLOADONLY;
    int guard = -1;
    if (cancelled)
        return STOP;
    if (worker->mode == LIVE)
        guard = guard_database(handle);
    enum result result = STOP;
    if (lock_transaction(handle, flags) < 0) {
        report_transaction_error(alpm_errno(handle), NULL);
        goto unlock_guard;
    }
    if (guard >= 0 && linkat(AT_FDCWD, alpm_option_get_lockfile(handle), guard, OWNED_LOCK, 0) < 0) {
        int err = errno;
        check_alpm(handle, alpm_trans_release(handle), "Release the package database");
        errno = err;
        system_error("Cannot record the Anser lock in", alpm_option_get_dbpath(handle));
    }
    if (guard >= 0 && fsync(guard) < 0)
        system_error("Cannot sync the Anser lock record in", alpm_option_get_dbpath(handle));
    json_object *plan = NULL;
    bool files_started = false;
    alpm_errno_t error = ALPM_ERR_OK;
    alpm_list_t *details = NULL;
    bool boot = false, upgrading = false;
    if (cancelled)
        goto done;

    for (size_t i = 0; i < count(removed); i++) {
        const char *name = json_object_get_string(json_object_array_get_idx(removed, i));
        alpm_pkg_t *pkg = alpm_db_get_pkg(local, name);
        if (!pkg)
            continue;
        if (contains(get(worker->options, "HoldPkg"), name)) {
            fprintf(stderr, "Package %s is held by the system configuration.\n", name);
            goto done;
        }
        if (alpm_remove_pkg(handle, pkg) < 0)
            goto failed;
        boot |= reboot_package(pkg);
    }
    for (size_t i = 0; i < count(pinned); i++) {
        const char *file = json_object_get_string(json_object_array_get_idx(pinned, i));
        alpm_pkg_t *pkg = NULL;
        if (alpm_pkg_load(handle, file, 1, ALPM_SIG_PACKAGE, &pkg) < 0)
            goto failed;
        const char *name = alpm_pkg_get_name(pkg);
        json_object *pin = get(get(packages, "rc"), name);
        const char *version = string_at(pin, "version");
        if (!contains(wanted, name) || !version || strcmp(version, alpm_pkg_get_version(pkg))) {
            fprintf(stderr, "Unexpected name or version in pinned archive %s.\n", file);
            alpm_pkg_free(pkg);
            goto done;
        }
        if (alpm_add_pkg(handle, pkg) < 0) {
            error = alpm_errno(handle);
            alpm_pkg_free(pkg);
            goto done;
        }
    }
    for (size_t i = 0; i < count(wanted); i++) {
        const char *name = json_object_get_string(json_object_array_get_idx(wanted, i));
        if (alpm_db_get_pkg(local, name) || alpm_pkg_find(alpm_trans_get_add(handle), name))
            continue;
        alpm_pkg_t *pkg = repo_package(handle, name);
        if (!pkg) {
            if (last_attempt)
                fprintf(stderr, "Package %s is unavailable from the configured repositories.\n", name);
            result = RETRY;
            goto done;
        }
        if (alpm_pkg_should_ignore(handle, pkg)) {
            fprintf(stderr, "Package %s is ignored by the system configuration.\n", name);
            goto done;
        }
        if (alpm_add_pkg(handle, pkg) < 0)
            goto failed;
    }
    if (full) {
        protect_pins(handle, get(packages, "rc"));
        if (alpm_sync_sysupgrade(handle, 0) < 0)
            goto failed;
    }
    if (alpm_trans_prepare(handle, &details) < 0)
        goto failed;
    for (alpm_list_t *item = alpm_trans_get_remove(handle); item; item = item->next) {
        if (!contains(removed, alpm_pkg_get_name(item->data))) {
            fprintf(stderr, "The transaction would remove %s.\n", alpm_pkg_get_name(item->data));
            goto done;
        }
    }
    for (alpm_list_t *item = alpm_trans_get_add(handle); item; item = item->next) {
        alpm_pkg_t *pkg = item->data;
        const char *name = alpm_pkg_get_name(pkg);
        if (contains(get(packages, "forbidden"), name) || contains(removed, name)) {
            fprintf(stderr, "The transaction would install disabled package %s.\n", name);
            goto done;
        }
        alpm_pkg_t *old = alpm_db_get_pkg(local, name);
        if (old && strcmp(alpm_pkg_get_version(old), alpm_pkg_get_version(pkg)))
            upgrading = true;
        boot |= reboot_package(pkg);
    }
    if (upgrading && !full && worker->mode == LIVE) {
        result = RETRY;
        goto done;
    }
    if (alpm_trans_get_add(handle) || alpm_trans_get_remove(handle)) {
        plan = transaction_plan(handle);
        if (expected && !json_object_equal(plan, expected)) {
            fputs("The trial resolved different package versions.\n", stderr);
            goto done;
        }
        if (worker->mode == LIVE && get(packages, "update"))
            fputs("Testing the package transaction on a snapshot...\n", stderr);
        if (worker->mode == LIVE &&
            !check_candidate(worker, packages, plan, full, upgrading || alpm_trans_get_remove(handle))) {
            result = RETRY;
            goto done;
        }
        if (cancelled)
            goto done;
        if (worker->mode == LIVE &&
            !run_system("/usr/bin/omarchy", (char *const[]){"omarchy", "snapshot", "create", NULL})) {
            fputs("Cannot create the pre-transaction system snapshot.\n", stderr);
            goto done;
        }
        if (worker->mode == FETCH && !alpm_trans_get_add(handle)) {
            result = SUCCESS;
            goto done;
        }
        if (cancelled)
            goto done;
        worker->commit_failed = false;
        worker->committing = false;
        worker->live_plan = worker->mode == LIVE ? plan : NULL;
        if (worker->mode == LIVE && get(packages, "update"))
            fputs("Installing the verified package transaction on the system...\n", stderr);
        int committed = alpm_trans_commit(handle, &details);
        files_started = worker->committing && worker->mode != FETCH;
        worker->committing = false;
        if (committed < 0)
            goto failed;
        if (worker->commit_failed) {
            fputs("The package transaction logged an error while committing files or running hooks.\n", stderr);
            goto done;
        }
        if (worker->mode == FETCH) {
            result = SUCCESS;
            goto done;
        }
        if (boot && worker->mode == LIVE)
            fputs("SYSTEM REBOOT REQUIRED: boot files changed in the package transaction.\n", stderr);
    } else if (worker->mode == LIVE && get(packages, "update")) {
        plan = transaction_plan(handle);
        if (!check_candidate(worker, packages, plan, full, false))
            goto done;
    } else if (expected && (json_object_object_length(get(expected, "add")) ||
                            json_object_object_length(get(expected, "remove")))) {
        fputs("The prepared trial transaction is unexpectedly empty.\n", stderr);
        goto done;
    }
    for (size_t i = 0; i < count(wanted); i++) {
        const char *name = json_object_get_string(json_object_array_get_idx(wanted, i));
        alpm_pkg_t *pkg = alpm_db_get_pkg(local, name);
        json_object *pin = get(get(packages, "rc"), name);
        const char *version = string_at(pin, "version");
        if (!pkg || !complete_record(handle, pkg) || (version && strcmp(version, alpm_pkg_get_version(pkg)))) {
            fprintf(stderr, "Package %s has no complete record after the transaction.\n", name);
            goto done;
        }
        if (pin) {
            const char *expected_hash = string_at(pin, "mtree_sha256");
            char *hash = manifest_digest(handle, pkg);
            bool matches = hash && expected_hash && !strcmp(hash, expected_hash);
            free(hash);
            if (!matches) {
                fprintf(stderr, "Installed %s has a different package manifest.\n", name);
                goto done;
            }
        }
        if (alpm_pkg_get_reason(pkg) != ALPM_PKG_REASON_EXPLICIT &&
            alpm_pkg_set_reason(pkg, ALPM_PKG_REASON_EXPLICIT) < 0)
            goto failed;
    }
    result = SUCCESS;
    goto done;

failed:
    error = alpm_errno(handle);
    if (!files_started && (error == ALPM_ERR_UNSATISFIED_DEPS || error == ALPM_ERR_RETRIEVE || error == ALPM_ERR_PKG_INVALID ||
        error == ALPM_ERR_DB_NOT_FOUND || error == ALPM_ERR_LIBCURL ||
        error == ALPM_ERR_PKG_INVALID_CHECKSUM || error == ALPM_ERR_PKG_INVALID_SIG ||
        error == ALPM_ERR_PKG_MISSING_SIG))
        result = RETRY;
done:
    if (error != ALPM_ERR_OK)
        report_transaction_error(error, details);
    if (worker->staged_catalogs) {
        if (umount(worker->active_catalogs) < 0)
            system_error("Cannot unmount the staged package catalogs at", worker->active_catalogs);
        if (result == SUCCESS) {
            sync_dir(worker->staged_catalogs);
            if (renameat2(AT_FDCWD, worker->staged_catalogs, AT_FDCWD, worker->active_catalogs, RENAME_EXCHANGE) < 0)
                system_error("Cannot publish the package catalogs in", worker->active_catalogs);
            sync_dir(alpm_option_get_dbpath(handle));
        }
    }
    json_object *update = get(packages, "update");
    if (worker->mode == LIVE && update && result == SUCCESS) {
        /* Publish the release checkpoint before clearing the transaction
           recovery record. An interruption can never select a newer release
           on retry after the verified packages have been installed. */
        json_object_object_add(update, "snapshot_taken", json_object_new_boolean(worker->journaled));
        put_string(update, "phase", "release");
        write_atomic("/var/lib/anser/update-job.json",
                     json_object_to_json_string_ext(update, JSON_C_TO_STRING_PLAIN));
    }
    if (worker->journaled && result == SUCCESS) {
        if (unlink(RECOVERY) < 0)
            system_error("Cannot clear", RECOVERY);
        sync_dir("/var/lib/anser");
    } else if (worker->journaled) {
        fprintf(stderr, "Live transaction incomplete. The recovery plan is in %s.\n", RECOVERY);
        result = STOP;
    }
    worker->live_plan = NULL;
    json_object_put(plan);
    check_alpm(handle, alpm_trans_release(handle), "Release the package database");
    if (guard >= 0 && unlinkat(guard, OWNED_LOCK, 0) < 0)
        system_error("Cannot release the Anser lock record in", alpm_option_get_dbpath(handle));
unlock_guard:
    if (guard >= 0) {
        close(guard);
        if (cancelled) {
            fprintf(stderr, "Package transaction interrupted by signal %d.\n", (int)cancelled);
            result = STOP;
        }
    }
    return result;
}

static void rotate_mirrors(alpm_handle_t *handle)
{
    for (alpm_list_t *item = alpm_get_syncdbs(handle); item; item = item->next) {
        alpm_db_t *db = item->data;
        alpm_list_t *servers = alpm_db_get_servers(db);
        if (servers && servers->next) {
            char *first = strf("%s", (char *)servers->data);
            check_alpm(handle, alpm_db_remove_server(db, first), "Select alternate mirror");
            check_alpm(handle, alpm_db_add_server(db, first), "Keep previous mirror as fallback");
        }
    }
}

static bool refresh_catalogs(alpm_handle_t *handle, struct package_config settings, const char *staged)
{
    json_object_object_foreach(settings.sections, name, repo) {
        if (cancelled)
            return false;
        if (!strcmp(name, "options"))
            continue;
        alpm_db_t *db = NULL;
        for (alpm_list_t *i = alpm_get_syncdbs(handle); i; i = i->next)
            if (!strcmp(alpm_db_get_name(i->data), name))
                db = i->data;
        if (!db)
            fatal("Missing configured repository %s.", name);
        if (!(usage_bits(get(repo, "Usage")) & ALPM_DB_USAGE_SYNC)) {
            if (alpm_db_get_valid(db) < 0)
                return false;
            continue;
        }
        json_object *servers = get(repo, "Server");
        bool valid = false;
        for (size_t n = 0; n < count(servers); n++) {
            const char *url = json_object_get_string(json_object_array_get_idx(servers, n));
            check_alpm(handle, alpm_db_set_servers(db, NULL), "Reset catalog mirrors");
            check_alpm(handle, alpm_db_add_server(db, url), "Select catalog mirror");
            alpm_list_t *list = alpm_list_add(NULL, db);
            valid = alpm_db_update(handle, list, 1) >= 0 && alpm_db_get_valid(db) == 0;
            alpm_list_free(list);
            if (valid)
                break;
            fprintf(stderr, "Catalog %s from %s: %s.\n", name, url, alpm_strerror(alpm_errno(handle)));
            check_alpm(handle, alpm_db_unregister(db), "Release rejected catalog");
            const char *suffixes[] = {".db", ".db.sig", ".db.part", ".db.sig.part"};
            for (size_t i = 0; i < sizeof suffixes / sizeof *suffixes; i++) {
                char *file = strf("%s/%s%s", staged, name, suffixes[i]);
                if (unlink(file) < 0 && errno != ENOENT)
                    system_error("Cannot discard", file);
            }
            db = register_repo(handle, name, repo, alpm_option_get_default_siglevel(handle));
        }
        if (!valid)
            return false;
    }
    return true;
}

static int delete_work_file(const char *path, const struct stat *info, int type, struct FTW *walk)
{
    (void)info;
    (void)type;
    (void)walk;
    return remove(path);
}

static enum result apply_staged_catalogs(struct package_config settings, json_object *packages,
                                         const char *staged, const char *current)
{
    fflush(NULL);
    pid_t pid = fork();
    if (pid < 0)
        system_error("Cannot start", "the aligned transaction");
    if (!pid) {
        if (unshare(CLONE_NEWNS) < 0 || mount(NULL, "/", NULL, MS_REC | MS_PRIVATE, NULL) < 0 ||
            mount(staged, current, NULL, MS_BIND, NULL) < 0)
            system_error("Cannot use the verified package catalogs at", current);
        struct transaction worker = {.staged_catalogs = staged, .active_catalogs = current,
                                     .show_events = get(packages, "update") != NULL};
        alpm_handle_t *handle = open_database(settings, settings.dbpath, true, &worker);
        enum result result = transact(&worker, packages, true, true, NULL);
        alpm_release(handle);
        fflush(NULL);
        _exit(result == SUCCESS ? 0 : 1);
    }
    int status;
    while (waitpid(pid, &status, 0) < 0)
        if (errno != EINTR)
            system_error("Cannot wait for", "the aligned transaction");
    return WIFEXITED(status) && WEXITSTATUS(status) == 0 ? SUCCESS : STOP;
}

static enum result refresh_and_align(struct package_config settings, json_object *packages)
{
    char *work = strf("%s/.anser-sync-XXXXXX", settings.dbpath);
    if (!mkdtemp(work))
        system_error("Cannot stage the package catalogs in", settings.dbpath);
    if (chmod(work, 0755) < 0)
        system_error("Cannot stage the package database in", work);
    const char *staged = strf("%s/sync", work);
    const char *current = strf("%s/sync", settings.dbpath);
    if (mkdir(staged, 0755) < 0 || chmod(staged, 0755) < 0)
        system_error("Cannot stage catalogs in", work);
    json_object_object_foreach(settings.sections, name, repo) {
        if (!strcmp(name, "options"))
            continue;
        bool sync = usage_bits(get(repo, "Usage")) & ALPM_DB_USAGE_SYNC;
        const char *files[] = {".files", ".files.sig", ".db", ".db.sig"};
        for (size_t i = 0; i < sizeof files / sizeof *files; i++) {
            if (i >= 2 && sync)
                continue;
            const char *source = strf("%s/%s%s", current, name, files[i]);
            if (access(source, R_OK) == 0 &&
                link(source, strf("%s/%s%s", staged, name, files[i])) < 0)
                system_error("Cannot reference", source);
        }
    }
    struct transaction trial = {.show_events = get(packages, "update") != NULL};
    alpm_handle_t *handle = open_database(settings, work, true, &trial);
    bool valid = refresh_catalogs(handle, settings, staged);
    alpm_release(handle);
    enum result result = STOP;
    if (valid && !cancelled) {
        if (mkdir(current, 0755) < 0 && errno != EEXIST)
            system_error("Cannot create", current);
        result = apply_staged_catalogs(settings, packages, staged, current);
    }
    if (nftw(work, delete_work_file, 16, FTW_DEPTH | FTW_PHYS) < 0)
        fprintf(stderr, "Cannot remove temporary package catalogs in %s.\n", work);
    return cancelled ? STOP : result;
}

int reconcile_packages(json_object *packages, const char *config, bool refresh, bool image)
{
    if (geteuid())
        fatal("Package changes require root privileges.");
    if (!image)
        watch_transaction_signals();
    struct package_config settings = read_config(config ? config : CONFIG);
    struct transaction worker = {.mode = image ? IMAGE : LIVE};
    alpm_handle_t *handle = open_database(settings, settings.dbpath, true, &worker);
    enum result result = RETRY;
    if (!refresh)
        result = transact(&worker, packages, false, false, NULL);
    if (result == RETRY && !image) {
        /* libalpm removes a bad cached archive at our callback's request. */
        alpm_release(handle);
        worker = (struct transaction){.mode = LIVE};
        handle = open_database(settings, settings.dbpath, true, &worker);
        rotate_mirrors(handle);
        result = transact(&worker, packages, false, false, NULL);
    }
    if (result == RETRY && refresh) {
        alpm_list_t *repos = alpm_get_syncdbs(handle);
        if (alpm_db_update(handle, repos, 0) < 0)
            report_transaction_error(alpm_errno(handle), NULL);
        else
            result = transact(&worker, packages, false, true, NULL);
    }
    alpm_release(handle);
    if (result == RETRY && !image)
        result = refresh_and_align(settings, packages);
    json_object_put(settings.sections);
    if (image && !refresh && result == RETRY)
        return 75; /* The ISO can try its online repositories. No package writes began. */
    return result == SUCCESS ? 0 : 1;
}

int package_command(int argc, char **argv)
{
    const char *action = argc > 0 ? argv[0] : "";
    if (!strcmp(action, "upgrade") && argc == 1) {
        if (geteuid()) fatal("System updates require root privileges.");
        watch_transaction_signals();
        json_object *packages = parse_json(read_stream(stdin, "system update"));
        if (!get(packages, "update")) fatal("Missing system update context.");
        struct package_config config = read_config(CONFIG);
        enum result result = refresh_and_align(config, packages);
        json_object_put(packages);
        json_object_put(config.sections);
        return result == SUCCESS ? 0 : 1;
    }
    if ((!strcmp(action, "fetch") || !strcmp(action, "candidate")) && argc == 1) {
        if (geteuid() || access("/run/anser-trial", F_OK))
            fatal("This operation runs in the trial installation.");
        json_object *request = parse_json(read_stream(stdin, "trial package request"));
        json_object *plan = get(request, "plan"), *packages = get(request, "packages");
        if (!json_object_is_type(packages, json_type_object) || !json_object_is_type(plan, json_type_object))
            fatal("Invalid trial package request.");
        struct package_config settings = read_config(CONFIG);
        struct transaction worker = {.mode = !strcmp(action, "fetch") ? FETCH : CANDIDATE,
                                     .show_events = get(packages, "update") != NULL};
        alpm_handle_t *handle = open_database(settings, settings.dbpath, true, &worker);
        bool full = json_object_get_boolean(get(request, "full"));
        enum result result = transact(&worker, packages, full, true, plan);
        if (result == RETRY && worker.mode == FETCH) {
            rotate_mirrors(handle);
            result = transact(&worker, packages, full, true, plan);
        }
        alpm_release(handle);
        json_object_put(settings.sections);
        json_object_put(request);
        return result == SUCCESS ? 0 : 1;
    }
    if (!strcmp(action, "inventory") && argc <= 2) {
        json_object *packages = package_inventory(argc == 2 ? argv[1] : NULL);
        puts(json_object_to_json_string_ext(packages, JSON_C_TO_STRING_PLAIN));
        json_object_put(packages);
        return 0;
    }
    if (!strcmp(action, "apply") && argc == 1) {
        json_object *packages = parse_json(read_stream(stdin, "package request"));
        if (!json_object_is_type(packages, json_type_object))
            fatal("Invalid package request.");
        int result = reconcile_packages(packages, NULL, false, false);
        json_object_put(packages);
        return result;
    }
    if (!strcmp(action, "image") && (argc == 2 || argc == 3)) {
        json_object *packages = parse_json(read_file(argv[1]));
        if (!json_object_is_type(packages, json_type_object))
            fatal("Invalid image package request.");
        int result = reconcile_packages(packages, argc == 3 ? argv[2] : NULL, true, true);
        json_object_put(packages);
        return result;
    }
    if (!strcmp(action, "cached") && argc == 3) {
        json_object *packages = parse_json(read_file(argv[1]));
        if (!json_object_is_type(packages, json_type_object))
            fatal("Invalid image package request.");
        int result = reconcile_packages(packages, argv[2], false, true);
        json_object_put(packages);
        return result;
    }
    if ((!strcmp(action, "owner") || !strcmp(action, "files") || !strcmp(action, "manifest")) && argc == 2) {
        struct package_config settings = read_config(CONFIG);
        alpm_handle_t *handle = open_database(settings, settings.dbpath, false, NULL);
        int rc = 2;  /* Valid query, no matching package. Database errors exit with status 1. */
        if (!strcmp(action, "owner")) {
            const char *path = argv[1] + (argv[1][0] == '/');
            for (alpm_list_t *i = installed_packages(handle); i; i = i->next) {
                if (alpm_filelist_contains(alpm_pkg_get_files(i->data), path)) {
                    puts(alpm_pkg_get_name(i->data));
                    rc = 0;
                    break;
                }
            }
        } else {
            (void)installed_packages(handle);
            alpm_pkg_t *pkg = alpm_db_get_pkg(alpm_get_localdb(handle), argv[1]);
            if (pkg && !strcmp(action, "manifest")) {
                char *hash = manifest_digest(handle, pkg);
                puts(hash ? hash : "");
                free(hash);
                rc = 0;
            } else if (pkg) {
                alpm_filelist_t *files = alpm_pkg_get_files(pkg);
                for (size_t i = 0; i < files->count; i++)
                    printf("/%s\n", files->files[i].name);
                rc = 0;
            }
        }
        alpm_release(handle);
        json_object_put(settings.sections);
        return rc;
    }
    fatal("Invalid package helper command.");
}
