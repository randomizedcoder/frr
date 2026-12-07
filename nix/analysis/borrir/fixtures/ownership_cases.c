/* One function per row of expected.json. Declarations mirror lib/memory.h,
 * lib/stream.h, lib/json.h and lib/vty.h. */
#include <stddef.h>
#include <stdint.h>

struct memtype { int x; };
extern struct memtype MTYPE_TMP[1];
extern void *qmalloc(struct memtype *mt, size_t size) __attribute__((malloc, returns_nonnull));
extern void *qrealloc(struct memtype *mt, void *ptr, size_t size) __attribute__((returns_nonnull));
extern char *qstrdup(struct memtype *mt, const char *str);
extern void qfree(struct memtype *mt, void *ptr);
#define XFREE(mt, p) do { qfree(mt, p); p = NULL; } while (0)

struct stream;
extern struct stream *stream_new(size_t);
extern void stream_free(struct stream *);
extern int stream_putc(struct stream *, uint8_t);
extern void stream_fifo_push(void *fifo, struct stream *);

struct json_object;
struct vty;
extern struct json_object *json_object_new_object(void);
extern void json_object_free(struct json_object *);
extern void json_object_string_add(struct json_object *, const char *, const char *);
extern int json_object_object_add(struct json_object *, const char *, struct json_object *);
extern int vty_json(struct vty *, struct json_object *);
extern int vty_out(struct vty *, const char *, ...);

int x_use_after_free(void) { int *p = qmalloc(MTYPE_TMP, 4); qfree(MTYPE_TMP, p); return *p; }
void x_double_free(void) { int *p = qmalloc(MTYPE_TMP, 4); qfree(MTYPE_TMP, p); qfree(MTYPE_TMP, p); }
int x_leak(int bad) { int *p = qmalloc(MTYPE_TMP, 4); if (bad) return 1; XFREE(MTYPE_TMP, p); return 0; }
void x_safe(void) { int *p = qmalloc(MTYPE_TMP, 4); *p = 1; XFREE(MTYPE_TMP, p); XFREE(MTYPE_TMP, p); }
int x_realloc_old(void) { int *p = qmalloc(MTYPE_TMP, 4); int *q = qrealloc(MTYPE_TMP, p, 8); int r = *p; qfree(MTYPE_TMP, q); return r; }
void x_strdup_null(const char *s) { char *d = qstrdup(MTYPE_TMP, s); if (!d) return; XFREE(MTYPE_TMP, d); }
struct holder { int *p; };
void x_handoff(struct holder *h) { h->p = qmalloc(MTYPE_TMP, 4); }
void x_printed_leak(struct vty *vty, const char *s) { char *d = qstrdup(MTYPE_TMP, s); vty_out(vty, "%s\n", d); }

void s_leak(int bad) { struct stream *s = stream_new(8); stream_putc(s, 1); if (bad) return; stream_free(s); }
void s_handoff(void *fifo) { struct stream *s = stream_new(8); stream_putc(s, 1); stream_fifo_push(fifo, s); }
void s_use_after_free(void) { struct stream *s = stream_new(8); stream_free(s); stream_putc(s, 1); }

int j_safe(struct vty *vty) { struct json_object *j = json_object_new_object(); json_object_string_add(j, "a", "b"); return vty_json(vty, j); }
int j_leak(struct vty *vty, int bad) { struct json_object *j = json_object_new_object(); json_object_string_add(j, "a", "b"); if (bad) return 1; return vty_json(vty, j); }
int j_free_after_vty(struct vty *vty) { struct json_object *j = json_object_new_object(); vty_json(vty, j); json_object_free(j); return 0; }
void j_child(struct json_object *parent) { struct json_object *c = json_object_new_object(); json_object_object_add(parent, "c", c); }
void j_parent_leak(struct json_object *child) { struct json_object *p = json_object_new_object(); json_object_object_add(p, "c", child); }

int *stack_escape(void) { int x = 0; return &x; }
