/* postfilter fixtures: findings whose shapes the 2026-12-07 adjudication
 * classified as FPs, plus the negatives that must stay in review.
 * Expected classifications in fp_expected.json.
 *
 * Functions are external (not static) so clang emits them even though
 * nothing calls them.
 */

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include <string.h>

struct vty;
struct json_object;

/* stand-ins for FRR helpers; ownership.json matches by name */
struct json_object *json_object_new_object(void);
struct json_object *json_object_object_add(struct json_object *,
					   const char *, struct json_object *);
void vty_out(struct vty *, const char *, ...);
int vty_json(struct vty *, struct json_object *);
void vty_json_empty(struct vty *, struct json_object *);

/* FRR's debug helper shape: a defined callee taking const char * --
 * borrIR models the string parameter as mutated (the printIfMin family) */
void dbg_name(int level, const char *name, const char *value)
{
	vty_out(NULL, "%s %s", name, value);
}

/* ---- E0004: const string into a read-only sink ---- */
/* expect: E0004 fp "const string" */
void fp_string(void)
{
	dbg_name(0, "peer-up", "shutdown");
}

/* ---- E0007: correlated guard (free under the same guard) ---- */
/* expect: E0007 fp "freed, escaped or NULL on every path" */
int fp_correlated(struct vty *vty, bool uj)
{
	struct json_object *json = NULL;

	if (uj)
		json = json_object_new_object();
	else
		vty_out(vty, "text\n");

	if (uj)
		vty_json(vty, json);

	return 0;
}

/* ---- E0007: the real leak (must stay in review) ---- */
/* expect: E0007 keep */
int keep_leak(struct vty *vty, bool early)
{
	struct json_object *json = json_object_new_object();

	if (early)
		return 1; /* leaks: no free on this path */

	return vty_json(vty, json);
}

/* ---- E0007: null/OOM guard, only reachable with the value NULL ---- */
/* expect: E0007 fp "NULL" */
int fp_oom(struct vty *vty, bool uj)
{
	struct json_object *json = NULL;

	if (uj)
		json = json_object_new_object();
	if (!json)
		return 1; /* not a leak: json is NULL here */

	return vty_json(vty, json);
}

/* ---- E0007: aggregate transfer (the zebra_vxlan args[] shape) ---- */
struct walk {
	struct vty *vty;
	struct json_object *json;
};
void walk_cb(struct walk *w);

/* expect: E0007 fp "freed, escaped or NULL" (json stored into args) */
int fp_escape(struct vty *vty)
{
	struct json_object *json = json_object_new_object();
	struct walk w;

	w.vty = vty;
	w.json = json;
	walk_cb(&w);
	return 0;
}

/* ---- E0003/E0006: aggregate-field borrow (the conf_copy shape) ---- */
struct item {
	int a;
	int b;
};
struct holder {
	struct item items[4];
	int n;
};

/* expect: E0003 or E0006 fp "aggregate-field borrow" */
void fp_aggregate(struct holder *h, struct item *src)
{
	int i;

	for (i = 0; i < 4; i++)
		h->items[i] = src[i];
	h->n = 4;
}

/* ---- E0003/E0006: memmove (defined overlap) ---- */
/* expect: E0003 fp "memmove" */
void fp_memmove(int *buf, int n)
{
	memmove(buf, buf + 1, (n - 1) * sizeof(int));
}
