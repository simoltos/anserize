#ifndef ANSER_H
#define ANSER_H

#include <json.h>
#include <stdbool.h>
#include <stddef.h>
#include <stdio.h>
#include <sys/stat.h>

_Noreturn void fatal(const char *format, ...) __attribute__((format(printf, 1, 2)));
_Noreturn void system_error(const char *action, const char *path);
char *strf(const char *format, ...) __attribute__((format(printf, 1, 2)));
void free_strings(void);
bool ends_with(const char *text, const char *suffix);
bool regular(const char *path, struct stat *info);
void sync_dir(const char *path);
char *read_file(const char *path);
char *read_stream(FILE *stream, const char *description);
void write_atomic(const char *path, const char *text);
int run_json_helper(const char *executable, const char *action, json_object *request);
json_object *get(json_object *obj, const char *key);
const char *string_at(json_object *obj, const char *key);
void put_string(json_object *obj, const char *key, const char *value);
json_object *parse_json(const char *text);

json_object *parse_asr(const char *path, const char *contents);
json_object *read_asr(const char *path);
const char *with_package(const char *contents, json_object *options, const char *name);
bool package_name(const char *name);
json_object *defaults(void);
#define FIREFOX_PROFILES "apps.firefox.profiles"
const char *addon_profile(const char *key);
bool personal_option(const char *key);
void check_scope(json_object *options, const char *source, bool user);
json_object *user_plan(json_object *options, const char *source);
json_object *split_profile(const char *source, const char *contents);
json_object *make_plan(json_object *overrides, const char *source);
void show_defaults(void);
int package_command(int argc, char **argv);
int reconcile_packages(json_object *packages, const char *config, bool refresh, bool image);
json_object *package_inventory(const char *config);

#endif
