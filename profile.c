#include "anser.h"

#include <ctype.h>
#include <errno.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

struct parser {
    const char *file;
    const char *contents;
    const char *next;
    const char *item_end;
    unsigned line, column;
    json_object *assignments;
    json_object *dictionary;
};

static _Noreturn void syntax(struct parser *parser, const char *message)
{
    fatal("%s:%u:%u: %s", parser->file, parser->line, parser->column, message);
}

static void advance(struct parser *parser)
{
    if (*parser->next == '\n') {
        parser->line++;
        parser->column = 1;
    } else {
        parser->column++;
    }
    parser->next++;
}

static void space(struct parser *parser)
{
    for (;;) {
        while (isspace((unsigned char)*parser->next))
            advance(parser);
        if (*parser->next != '#')
            return;
        while (*parser->next && *parser->next != '\n')
            advance(parser);
    }
}

static bool take(struct parser *parser, char symbol)
{
    space(parser);
    if (*parser->next != symbol)
        return false;
    advance(parser);
    return true;
}

static void expect(struct parser *parser, char symbol)
{
    if (!take(parser, symbol))
        syntax(parser, strf("Expected '%c'.", symbol));
}

static bool letter(char c)
{
    return (c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z');
}

static bool digit(char c)
{
    return c >= '0' && c <= '9';
}

static bool identifier_char(char c)
{
    return letter(c) || digit(c) || c == '_' || c == '-';
}

static json_object *string(struct parser *parser)
{
    const char *start = parser->next;
    advance(parser);
    while (*parser->next && (unsigned char)*parser->next >= 0x20) {
        char c = *parser->next;
        advance(parser);
        if (c == '"') {
            int length = (int)(parser->next - start);
            json_tokener *tokener = json_tokener_new();
            if (!tokener)
                fatal("Out of memory.");
            json_tokener_set_flags(tokener, JSON_TOKENER_STRICT | JSON_TOKENER_VALIDATE_UTF8);
            json_object *value = json_tokener_parse_ex(tokener, start, length);
            bool valid = json_tokener_get_error(tokener) == json_tokener_success;
            json_tokener_free(tokener);
            if (!valid || !json_object_is_type(value, json_type_string))
                syntax(parser, "Invalid quoted string.");
            const char *text = json_object_get_string(value);
            if (strlen(text) != (size_t)json_object_get_string_len(value))
                syntax(parser, "A string cannot contain a zero byte.");
            return value;
        }
        if (c == '\\' && *parser->next && (unsigned char)*parser->next >= 0x20)
            advance(parser);
    }
    syntax(parser, "Unterminated string.");
}

static const char *key(struct parser *parser, bool profile_name)
{
    space(parser);
    if (*parser->next == '"') {
        json_object *value = string(parser);
        const char *name = strf("%s", json_object_get_string(value));
        json_object_put(value);
        if (!*name || (!profile_name && strchr(name, '.')) || strpbrk(name, "\n\r"))
            syntax(parser, "Use a single key between the quotes.");
        return name;
    }
    const char *start = parser->next;
    if (!letter(*start) && *start != '_')
        syntax(parser, "Expected a key.");
    while (identifier_char(*parser->next))
        advance(parser);
    return strf("%.*s", (int)(parser->next - start), start);
}

static json_object *value(struct parser *parser)
{
    space(parser);
    if (*parser->next == '"')
        return string(parser);
    if (take(parser, '[')) {
        json_object *list = json_object_new_array();
        parser->item_end = NULL;
        if (!take(parser, ']')) {
            do {
                space(parser);
                if (*parser->next != '"')
                    syntax(parser, "A list contains quoted strings.");
                json_object_array_add(list, string(parser));
                parser->item_end = parser->next;
            } while (take(parser, ','));
            expect(parser, ']');
        }
        return list;
    }
    if (!strncmp(parser->next, "true", 4) && !identifier_char(parser->next[4])) {
        parser->next += 4;
        parser->column += 4;
        return json_object_new_boolean(true);
    }
    if (!strncmp(parser->next, "false", 5) && !identifier_char(parser->next[5])) {
        parser->next += 5;
        parser->column += 5;
        return json_object_new_boolean(false);
    }
    if (digit(*parser->next) || (*parser->next == '-' && digit(parser->next[1]))) {
        char *end;
        errno = 0;
        long long number = strtoll(parser->next, &end, 10);
        if (errno == ERANGE)
            syntax(parser, "Integer out of range.");
        parser->column += (unsigned)(end - parser->next);
        parser->next = end;
        return json_object_new_int64(number);
    }
    syntax(parser, "Expected a boolean, integer, quoted string, or list.");
}

static bool is_block(json_object *dictionary, const char *path, unsigned parts)
{
    if (!strcmp(path, FIREFOX_PROFILES) ||
        (parts == 4 && !strncmp(path, FIREFOX_PROFILES ".", sizeof FIREFOX_PROFILES)))
        return true;
    size_t length = strlen(path);
    json_object_object_foreach(dictionary, name, original) {
        (void)original;
        if (strncmp(name, path, length) == 0 && name[length] == '.')
            return true;
    }
    return false;
}

static const char *next_key(struct parser *parser, const char *prefix, unsigned parts)
{
    const char *name = key(parser, prefix && !strcmp(prefix, FIREFOX_PROFILES));
    if (prefix && !strncmp(prefix, FIREFOX_PROFILES ".", sizeof FIREFOX_PROFILES) &&
        (parts != 4 || strcmp(name, "addons")))
        syntax(parser, "Expected addons after the Firefox profile name.");
    return prefix ? strf("%s.%s", prefix, name) : name;
}

static void statements(struct parser *parser, const char *prefix, unsigned depth, unsigned prefix_parts)
{
    if (depth > 16)
        syntax(parser, "Too many nested blocks.");
    space(parser);
    while (*parser->next && *parser->next != '}') {
        unsigned line = parser->line;
        unsigned parts = prefix_parts;
        const char *path = next_key(parser, prefix, parts++);
        while (take(parser, '.'))
            path = next_key(parser, path, parts++);
        if (strlen(path) > 256)
            syntax(parser, "Key is too long.");
        if (take(parser, '{')) {
            if (!is_block(parser->dictionary, path, parts))
                fatal("%s:%u: Unknown block %s.", parser->file, line, path);
            statements(parser, path, depth + 1, parts);
            expect(parser, '}');
            take(parser, ';');
        } else {
            if (!strncmp(path, FIREFOX_PROFILES ".", sizeof FIREFOX_PROFILES) && parts != 5)
                syntax(parser, "Set the addons list for this Firefox profile.");
            expect(parser, '=');
            space(parser);
            json_object *data = value(parser);
            const char *end = parser->next;
            expect(parser, ';');
            json_object *earlier = get(parser->assignments, path);
            if (earlier)
                fatal("%s:%u: %s is already set on line %d.", parser->file,
                      line, path, json_object_get_int(get(earlier, "line")));
            json_object *assignment = json_object_new_object();
            json_object_object_add(assignment, "line", json_object_new_int64(line));
            json_object_object_add(assignment, "value", data);
            if (!strcmp(path, "packages.install")) {
                const char *insert = parser->item_end ? parser->item_end : end - 1;
                json_object_object_add(assignment, "insert", json_object_new_int64(insert - parser->contents));
            }
            json_object_object_add(parser->assignments, path, assignment);
        }
        space(parser);
    }
}

json_object *parse_asr(const char *path, const char *contents)
{
    if (!ends_with(path, ".asr"))
        fatal("Use an .asr profile: %s", path);
    struct parser parser = {.file = path, .contents = contents, .next = contents, .line = 1, .column = 1,
                            .assignments = json_object_new_object(), .dictionary = defaults()};
    statements(&parser, NULL, 0, 0);
    if (*parser.next)
        syntax(&parser, "Unexpected '}'.");
    json_object_put(parser.dictionary);
    return parser.assignments;
}

const char *with_package(const char *contents, json_object *options, const char *name)
{
    json_object *entry = get(options, "packages.install");
    if (!entry)
        return strf("%s%s\npackages.install = [\"%s\"];\n", contents,
                    *contents && !ends_with(contents, "\n") ? "\n" : "", name);
    json_object *items = get(entry, "value");
    size_t count = json_object_array_length(items);
    for (size_t i = 0; i < count; i++)
        if (!strcmp(json_object_get_string(json_object_array_get_idx(items, i)), name))
            return contents;
    int offset = json_object_get_int(get(entry, "insert"));
    return strf("%.*s%s\"%s\"%s", offset, contents, count ? ", " : "", name, contents + offset);
}

json_object *split_profile(const char *source, const char *contents)
{
    json_object *options = parse_asr(source, contents);
    char *root = NULL, *user = NULL;
    size_t root_size = 0, user_size = 0;
    FILE *machine = open_memstream(&root, &root_size), *personal = open_memstream(&user, &user_size);
    if (!machine || !personal)
        system_error("Cannot split", source);
    json_object_object_foreach(options, key, entry) {
        json_object *data = get(entry, "value");
        const char *value = json_object_to_json_string_ext(data, JSON_C_TO_STRING_SPACED);
        if (personal_option(key)) {
            const char *name = addon_profile(key);
            if (name) {
                json_object *quoted = json_object_new_string(name);
                fprintf(personal, "%s.%s.addons = %s;\n", FIREFOX_PROFILES,
                        json_object_to_json_string_ext(quoted, JSON_C_TO_STRING_PLAIN), value);
                json_object_put(quoted);
            } else {
                fprintf(personal, "%s = %s;\n", key, value);
            }
        } else {
            fprintf(machine, "%s = %s;\n", key, value);
        }
    }
    json_object *icons = get(options, "desktop.icons.enable");
    if (icons && !get(options, "desktop.icons.provider"))
        fprintf(machine, "desktop.icons.provider = %s;\n",
                json_object_to_json_string(get(icons, "value")));
    if (fclose(machine) != 0 || fclose(personal) != 0)
        system_error("Cannot split", source);
    json_object *system_options = parse_asr(source, user_size ? root : contents);
    check_scope(system_options, source, false);
    json_object_put(make_plan(system_options, source));
    json_object_put(system_options);
    json_object *user_options = parse_asr(source, user);
    json_object_put(user_plan(user_options, source));
    json_object_put(user_options);
    json_object *result = json_object_new_object();
    put_string(result, "root", user_size ? root : contents);
    put_string(result, "user", user);
    free(root);
    free(user);
    json_object_put(options);
    return result;
}

json_object *read_asr(const char *path)
{
    return parse_asr(path, read_file(path));
}
