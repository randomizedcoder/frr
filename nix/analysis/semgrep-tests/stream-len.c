/* Fixture for stream-len-to-memcpy-unchecked, fixed-array-stream-get,
 * ntohs-len-to-memcpy and copy-len-subtraction. */
#include <string.h>

void positive_getc(struct stream *s, char *dst)
{
	int len;

	len = stream_getc(s);
	// ruleid: stream-len-to-memcpy-unchecked
	memcpy(dst, stream_pnt(s), len);
}

void positive_getw_stream_get(struct stream *s, char *dst)
{
	int len;

	len = stream_getw(s);
	// ruleid: stream-len-to-memcpy-unchecked
	stream_get(dst, s, len);
}

void negative_checked(struct stream *s, char *dst)
{
	int len;

	len = stream_getc(s);
	if (len > 16)
		return;
	// ok: stream-len-to-memcpy-unchecked
	memcpy(dst, stream_pnt(s), len);
}

void negative_checked_block(struct stream *s, char *dst)
{
	int len;

	len = stream_getw(s);
	if (len > STREAM_READABLE(s)) {
		return;
	}
	// ok: stream-len-to-memcpy-unchecked
	stream_get(dst, s, len);
}

void fixed_array(struct stream *s, int n)
{
	char buf[32];

	// ruleid: fixed-array-stream-get
	stream_get(buf, s, n);
	// ok: fixed-array-stream-get
	stream_get(buf, s, sizeof(buf));
	// ok: fixed-array-stream-get
	stream_get(buf, s, IPV4_MAX_BYTELEN);
}

void wire_len(char *d, char *s, struct hdr *h)
{
	// ruleid: ntohs-len-to-memcpy
	memcpy(d, s, ntohs(h->len));
	// ok: ntohs-len-to-memcpy
	memcpy(d, s, sizeof(*h));
	// ruleid: copy-len-subtraction
	memcpy(d, s, h->total - h->hdrlen);
	// ok: copy-len-subtraction
	memcpy(d, s, h->total);
}

void corner_check_after_copy(struct stream *s, char *dst)
{
	int len;

	len = stream_getc(s);
	// ruleid: stream-len-to-memcpy-unchecked
	memcpy(dst, stream_pnt(s), len);
	if (len > 16)
		return;
}

void corner_unrelated_check(struct stream *s, char *dst, int other)
{
	int len;

	len = stream_getl(s);
	if (other > 16)
		return;
	// ruleid: stream-len-to-memcpy-unchecked
	memcpy(dst, stream_pnt(s), len);
}
