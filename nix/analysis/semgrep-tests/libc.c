/* Fixture for the generic libc rules and snprintf-accumulate-offset. */
#include <stdio.h>
#include <string.h>
#include <stdlib.h>
#include <assert.h>

void strings(char *d, const char *s, size_t n)
{
	// ruleid: unsafe-sprintf
	sprintf(d, "%s", s);
	// ok: unsafe-sprintf
	snprintf(d, n, "%s", s);
	// ruleid: unsafe-strcpy-strcat
	strcpy(d, s);
	// ruleid: unsafe-strcpy-strcat
	strcat(d, s);
	// ok: unsafe-strcpy-strcat
	strlcpy(d, s, n);
	// ruleid: strncpy-usage
	strncpy(d, s, n);
}

void accumulate(char *buf, size_t size, int a, int b)
{
	size_t off = 0;

	// ruleid: snprintf-accumulate-offset
	off += snprintf(buf + off, size - off, "%d", a);
	// ok: snprintf-accumulate-offset
	snprintf(buf, size, "%d", b);
}

void formats(struct vty *vty, const char *user, int n)
{
	// ruleid: potential-format-string
	printf(user);
	// ok: potential-format-string
	printf("%s", user);
	// ruleid: potential-format-string
	vty_out(vty, user);
	// ok: potential-format-string
	vty_out(vty, "literal\n");
	// ruleid: potential-format-string
	zlog_debug(user);
	// ok: potential-format-string
	zlog_debug("value %d", n);
}

void misc(const char *s, int n, int i)
{
	// ruleid: atoi-usage
	int v = atoi(s);
	// ok: atoi-usage
	long w = strtol(s, NULL, 10);
	// ruleid: alloca-usage
	char *p = alloca(n);
	// ruleid: assert-side-effect
	assert(i++ < n);
	// ok: assert-side-effect
	assert(i < n);
	(void)v; (void)w; (void)p;
}
