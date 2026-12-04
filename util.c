#include "anser.h"

#include <errno.h>
#include <fcntl.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/wait.h>
#include <unistd.h>

struct string_allocation {
    char *value;
    struct string_allocation *next;
};

static struct string_allocation *strings;

void free_strings(void)
{
    while (strings) {
        struct string_allocation *next = strings->next;
        free(strings->value);
        free(strings);
        strings = next;
    }
}

static char *keep(char *value)
{
    struct string_allocation *item = malloc(sizeof *item);
    if (!value || !item)
        fatal("Out of memory.");
    item->value = value;
    item->next = strings;
    strings = item;
    return value;
}

char *strf(const char *format, ...)
{
    va_list args;
    char *result;
    va_start(args, format);
    int length = vasprintf(&result, format, args);
    va_end(args);
    if (length < 0)
        fatal("Out of memory.");
    return keep(result);
}

_Noreturn void fatal(const char *format, ...)
{
    va_list args;
    va_start(args, format);
    fputs("Error: ", stderr);
    vfprintf(stderr, format, args);
    fputc('\n', stderr);
    va_end(args);
    exit(EXIT_FAILURE);
}

_Noreturn void system_error(const char *action, const char *path)
{
    fatal("%s %s: %s", action, path, strerror(errno));
}

bool ends_with(const char *text, const char *suffix)
{
    size_t n = strlen(text), m = strlen(suffix);
    return n >= m && strcmp(text + n - m, suffix) == 0;
}

bool regular(const char *path, struct stat *info)
{
    struct stat result;
    if (lstat(path, &result) == -1) {
        if (errno == ENOENT)
            return false;
        system_error("Cannot inspect", path);
    }
    if (!S_ISREG(result.st_mode))
        fatal("Use a regular file: %s", path);
    if (info)
        *info = result;
    return true;
}

static const char *parent_dir(const char *path)
{
    const char *slash = strrchr(path, '/');
    return slash == path ? "/" : slash ? strf("%.*s", (int)(slash - path), path) : ".";
}

void sync_dir(const char *path)
{
    int fd = open(path, O_RDONLY | O_DIRECTORY | O_CLOEXEC | O_NOFOLLOW);
    if (fd == -1 || fsync(fd) == -1)
        system_error("Cannot sync directory", path);
    close(fd);
}

char *read_stream(FILE *stream, const char *description)
{
    enum { LIMIT = 16 * 1024 * 1024 };
    size_t length = 0, capacity = 4096;
    char *text = malloc(capacity);
    if (!text)
        fatal("Out of memory.");
    while (!feof(stream)) {
        if (length == capacity - 1) {
            if (capacity == LIMIT)
                fatal("Too much text in %s.", description);
            capacity *= 2;
            char *grown = realloc(text, capacity);
            if (!grown)
                fatal("Out of memory.");
            text = grown;
        }
        length += fread(text + length, 1, capacity - length - 1, stream);
        if (ferror(stream))
            system_error("Cannot read", description);
    }
    if (memchr(text, '\0', length))
        fatal("Unexpected zero byte in %s.", description);
    text[length] = '\0';
    return keep(text);
}

char *read_file(const char *path)
{
    int fd = open(path, O_RDONLY | O_NOFOLLOW | O_NONBLOCK | O_CLOEXEC);
    if (fd < 0)
        system_error("Cannot open", path);
    struct stat info;
    if (fstat(fd, &info) < 0 || !S_ISREG(info.st_mode))
        fatal("Use a regular file: %s", path);
    FILE *stream = fdopen(fd, "r");
    if (!stream)
        system_error("Cannot read", path);
    char *text = read_stream(stream, path);
    fclose(stream);
    return text;
}

void write_atomic(const char *path, const char *text)
{
    struct stat previous;
    bool exists = regular(path, &previous);
    char *temporary = strf("%s/.write-XXXXXX", parent_dir(path));
    int fd = mkostemp(temporary, O_CLOEXEC);
    if (fd < 0)
        system_error("Cannot create a temporary file for", path);
    FILE *stream = fdopen(fd, "w");
    if (!stream || fputs(text, stream) == EOF || fflush(stream) != 0 ||
        (exists && fchown(fd, previous.st_uid, previous.st_gid) != 0) ||
        fchmod(fd, exists ? previous.st_mode & 0777 : 0644) != 0 || fsync(fd) != 0 ||
        fclose(stream) != 0 || rename(temporary, path) != 0) {
        int saved = errno;
        unlink(temporary);
        errno = saved;
        system_error("Cannot write", path);
    }
    sync_dir(parent_dir(path));
}

int run_json_helper(const char *executable, const char *action, json_object *request)
{
    int input = memfd_create("anser-request", MFD_CLOEXEC);
    if (input < 0)
        system_error("Cannot prepare the configuration for", executable);
    FILE *stream = fdopen(input, "w+");
    if (!stream || fputs(json_object_to_json_string(request), stream) == EOF ||
        fflush(stream) || fseek(stream, 0, SEEK_SET))
        system_error("Cannot write the configuration for", executable);
    fflush(NULL);
    pid_t process = fork();
    if (process < 0)
        system_error("Cannot start", executable);
    if (process == 0) {
        if (dup2(input, STDIN_FILENO) < 0)
            _exit(126);
        execl(executable, executable, action, (char *)NULL);
        perror(executable);
        _exit(127);
    }
    fclose(stream);
    int result;
    while (waitpid(process, &result, 0) < 0) {
        if (errno != EINTR)
            system_error("Cannot wait for", executable);
    }
    return WIFEXITED(result) ? WEXITSTATUS(result) : 1;
}

json_object *get(json_object *obj, const char *key)
{
    json_object *value = NULL;
    json_object_object_get_ex(obj, key, &value);
    return value;
}

const char *string_at(json_object *obj, const char *key)
{
    json_object *value = get(obj, key);
    return json_object_is_type(value, json_type_string) ? json_object_get_string(value) : NULL;
}

void put_string(json_object *obj, const char *key, const char *value)
{
    json_object_object_add(obj, key, json_object_new_string(value));
}

json_object *parse_json(const char *text)
{
    if (!text)
        return NULL;
    json_tokener *parser = json_tokener_new();
    if (!parser)
        fatal("Out of memory.");
    json_tokener_set_flags(parser, JSON_TOKENER_STRICT | JSON_TOKENER_VALIDATE_UTF8);
    json_object *value = json_tokener_parse_ex(parser, text, (int)strlen(text) + 1);
    if (json_tokener_get_error(parser) != json_tokener_success) {
        json_object_put(value);
        value = NULL;
    }
    json_tokener_free(parser);
    return value;
}
