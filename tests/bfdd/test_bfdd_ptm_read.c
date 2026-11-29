// SPDX-License-Identifier: GPL-2.0-or-later
/*
 * bfdd ZAPI BFD peer messages with over-long profile names.
 *
 * _ptm_msg_read() copies the profile name of a register or deregister
 * message into bfd_peer_cfg.bpc_profile. A name that does not fit must
 * be refused, without writing past bpc_profile.
 *
 * Each case runs in a child process so that a sanitizer abort fails only
 * that case.
 */

#include <zebra.h>

#include <sys/wait.h>

#include "stream.h"

#include "bfdd/ptm_adapter.c"

enum kind { POSITIVE, NEGATIVE, BOUNDARY, CORNER };
static const char *const kind2str[] = { "positive", "negative", "boundary", "corner" };

#define PROFMAX ((int)sizeof(((struct bfd_peer_cfg *)0)->bpc_profile) - 1)

struct tcase {
	const char *description;
	enum kind kind;
	int profile_len;
	int expected; /* _ptm_msg_read() result */
};

static const struct tcase tcases[] = {
	{ "no profile", POSITIVE, 0, 0 },
	{ "profile name of 1 byte", POSITIVE, 1, 0 },
	{ "profile name of the buffer size - 1", BOUNDARY, PROFMAX, 0 },
	{ "profile name of the buffer size", BOUNDARY, PROFMAX + 1, -1 },
	{ "profile name of 255 bytes", CORNER, 255, -1 },
};

/* bfdd.c globals, needed to link bfdd/libbfd.a */
DEFINE_MGROUP(BFDD, "Bidirectional Forwarding Detection Daemon");
DEFINE_MTYPE(BFDD, BFDD_CLIENT, "BFD client data");
DEFINE_MTYPE(BFDD, BFDD_CLIENT_NOTIFICATION, "BFD client notification data");
struct event_loop *master;
struct bfd_global bglobal;
const struct bfd_diag_str_list diag_list[] = { { .str = NULL } };
const struct bfd_state_str_list state_list[] = { { .str = NULL } };

void socket_close(int *s)
{
}

static struct stream *build_msg(int profile_len)
{
	struct stream *s = stream_new(512);

	stream_putl(s, 1);	 /* pid */
	stream_putw(s, AF_INET); /* peer */
	stream_put_ipv4(s, htonl(0x0a000002));
	stream_putl(s, 300000);	 /* min_rx */
	stream_putl(s, 300000);	 /* min_tx */
	stream_putc(s, 3);	 /* detect multiplier */
	stream_putc(s, 0);	 /* single hop */
	stream_putw(s, AF_INET); /* local */
	stream_put_ipv4(s, htonl(0x0a000001));
	stream_putc(s, 0); /* minimum ttl */
	stream_putc(s, 0); /* interface name length */
	stream_putc(s, 0); /* cbit */
	stream_putc(s, profile_len);
	for (int i = 0; i < profile_len; i++)
		stream_putc(s, 'p');
	return s;
}

static int run_case(const struct tcase *tc)
{
	struct stream *s = build_msg(tc->profile_len);
	struct bfd_peer_cfg bpc;
	struct ptm_client *pc;
	int rv;

	rv = _ptm_msg_read(s, ZEBRA_BFD_DEST_REGISTER, VRF_DEFAULT, &bpc, &pc);
	stream_free(s);
	if (pc)
		pc_free(pc);
	if (rv != tc->expected)
		return 1;
	/* fields after bpc_profile are left as zeroed */
	if (bpc.vrf_id != 0 || bpc.bfd_name[0] != '\0' || bpc.bfd_name_len != 0)
		return 1;
	if (rv == 0 && strlen(bpc.bpc_profile) != (size_t)tc->profile_len)
		return 1;
	return 0;
}

int main(int argc, char **argv)
{
	int failures = 0;

	zlog_aux_init("NONE: ", ZLOG_DISABLED);
	TAILQ_INIT(&pcqueue);

	printf("bfdd ZAPI profile name tests\n\n");
	for (size_t i = 0; i < array_size(tcases); i++) {
		const struct tcase *tc = &tcases[i];
		pid_t pid;
		int status;
		bool ok;

		fflush(stdout);
		pid = fork();
		if (pid == 0)
			_exit(run_case(tc));
		ok = waitpid(pid, &status, 0) == pid && WIFEXITED(status) &&
		     WEXITSTATUS(status) == 0;
		printf("[%-8s] %s ... %s\n", kind2str[tc->kind], tc->description,
		       ok ? "OK" : "failed");
		if (!ok)
			failures++;
	}
	printf("\n%d of %zu cases failed\n", failures, array_size(tcases));
	return failures ? 1 : 0;
}
