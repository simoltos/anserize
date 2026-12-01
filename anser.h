#ifndef ANSER_H
#define ANSER_H

#include <json.h>
#include <stdbool.h>
#include <stddef.h>
#include <sys/stat.h>

_Noreturn void fatal(const char *format, ...) __attribute__((format(printf, 1, 2)));
_Noreturn void system_error(const char *action, const char *path);
char *strf(const char *format, ...) __attribute__((format(printf, 1, 2)));
void free_strings(void);
bool ends_with(const char *text, const char *suffix);
bool regular(const char *path, struct stat *info);
void sync_dir(const char *path);
char *read_file(const char *path);
void write_atomic(const char *path, const char *text);
void run_helper(const char *executable, const char *action, int input);
json_object *get(json_object *obj, const char *key);
const char *string_at(json_object *obj, const char *key);
void put_string(json_object *obj, const char *key, const char *value);
json_object *parse_json(const char *text);

json_object *parse_asr(const char *path, const char *contents);
json_object *read_asr(const char *path);
json_object *defaults(void);
#define FIREFOX_PROFILES "apps.firefox.profiles"
const char *addon_profile(const char *key);
json_object *make_plan(json_object *overrides, const char *source);
void show_defaults(void);

#endif
