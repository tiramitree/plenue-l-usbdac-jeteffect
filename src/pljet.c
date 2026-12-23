// SPDX-License-Identifier: GPL-2.0-only
/*
 * Loaded into EmflashApp (PLENUE L 1.40). Takes USB DAC audio from pl_jetpipe,
 * runs it through the player's own playback processing, writes it to the DAC.
 * Addresses belong to EmflashApp md5 1fc2638da60ef0da0aef89ee2d9d9acd.
 */
#include <alsa/asoundlib.h>
#include <errno.h>
#include <fcntl.h>
#include <pthread.h>
#include <sched.h>
#include <signal.h>
#include <stdarg.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/ioctl.h>
#include <sys/mman.h>
#include <sys/syscall.h>
#include <time.h>
#include <unistd.h>

#include "pl_jetpipe.h"

#define BLOCK 1024
/* In USB DAC mode the kernel allows 65536 bytes in 2 to 4 periods of at most 16384. */
#define DAC_PERIOD 2048
#define DAC_FRAMES 8192
#define LOG_PATH "/dev/shm/pljet.log"

#define app_process ((int (*)(unsigned, int, int32_t *, unsigned))0x4f318)
#define app_reset_effect ((void (*)(unsigned, int))0x93510)
#define app_change_effect ((void (*)(int, int, int, int))0x92e50)
#define app_effect_index ((int (*)(void))0x872c4)
#define app_output_state ((int (*)(void))0x27540)
#define app_user_slots ((int (*)(void))0x880a4)
#define app_set_user_slots ((int (*)(int, int))0x88488)
#define app_save_lock ((pthread_mutex_t *)0x133a448)
/* 6 dB steps taken off the signal for BBE and bass, and for the EQ; the player raises the
 * DAC volume (in 0.1 dB, right side) by the same amount. */
#define app_reserve_effect (*(volatile int16_t *)0x18822f4)
#define app_reserve_eq (*(volatile int16_t *)0xd26c44)
#define app_dac_volume (*(volatile int32_t *)0xda3dbc)
#define app_trim ((int (*)(void))0x87c7c)
#define app_rate (*(volatile unsigned *)0x109d95c)

static const struct { uint32_t addr, word; } app_code[] = {
	{ 0x4f318, 0xe92d4ff0 }, { 0x93510, 0xe92d41f0 }, { 0x92e50, 0xe92d40f0 },
	{ 0x872c4, 0xe3063230 }, { 0x27540, 0xe3083268 }, { 0x87c7c, 0xe3063958 },
	{ 0x880a4, 0xe3063230 }, { 0x88488, 0xe240c004 },
};

/* Entering DAC mode the player selects Normal (0x10) but keeps showing the saved effect.
 * The replacement passes setting_GetJetEffectIndex() instead. */
#define DAC_ENTRY 0x26d80
static const uint32_t dac_entry_stock[] = { 0xe3a01001, 0xe3a00010, 0xe1a02001, 0xe1a03001 };
static const uint32_t dac_entry_new[] = { 0xeb01814f, 0xe3a01001, 0xe1a02001, 0xe1a03001 };

/* BBE, Mach3Bass, 3D, MP, unused, reverb; EQ gain + 12, centre, width for ten bands;
 * reverb mode, chorus, chorus mode. User slots 0-15 come first, then Normal and BBE. */
#define EFFECT_WORDS 39
#define app_effects ((volatile int32_t (*)[EFFECT_WORDS])(0x1336230 + 0x20c))
static const signed char my_effects[][EFFECT_WORDS] = {
	/* Full Body: +5 up to 500 Hz, +1 to 4 kHz, +3 above, as cuts */
	{ 0, 0, 0, 0, 0, 0,
	  12, 12, 12, 14, 9, 9, 9, 9, 11, 11,
	  1, 1, 1, 1, 1, 1, 1, 1, 1, 1,  1, 1, 1, 0, 1, 1, 1, 1, 1, 2,
	  3, 0, 0 },
	/* Azure: open, slightly lifted mids, wider */
	{ 0, 0, 3, 0, 0, 0,
	  11, 11, 11, 10, 12, 10, 12, 11, 12, 13,
	  0, 2, 1, 1, 1, 1, 1, 1, 1, 1,  2, 1, 0, 1, 1, 1, 1, 2, 1, 1,
	  3, 0, 0 },
	/* Scarlet: warm and full, softer treble */
	{ 0, 0, 0, 0, 0, 0,
	  12, 12, 12, 12, 11, 12, 10, 10, 9, 11,
	  1, 1, 1, 1, 1, 1, 1, 1, 1, 1,  1, 1, 1, 1, 0, 1, 1, 1, 1, 1,
	  3, 0, 0 },
	/* Groove: moderate V shape */
	{ 0, 0, 0, 0, 0, 0,
	  13, 11, 10, 10, 8, 10, 10, 11, 12, 12,
	  2, 1, 1, 1, 1, 1, 1, 1, 1, 1,  1, 1, 1, 1, 1, 1, 1, 2, 1, 2,
	  3, 0, 0 },
	/* Night: ISO 226 difference between 60 and 75 phon */
	{ 0, 0, 0, 0, 0, 0,
	  11, 10, 9, 8, 9, 5, 7, 7, 6, 9,
	  1, 1, 1, 1, 1, 1, 1, 1, 1, 1,  1, 1, 1, 1, 1, 1, 1, 1, 1, 1,
	  3, 0, 0 },
	/* Soft BBE: BBE at 4 of 10 */
	{ 4, 0, 0, 0, 0, 0,
	  11, 11, 11, 11, 11, 11, 11, 11, 11, 11,
	  1, 1, 1, 1, 1, 1, 1, 1, 1, 1,  1, 1, 1, 1, 1, 1, 1, 1, 1, 1,
	  3, 0, 0 },
};

#define MY_EFFECTS ((int)(sizeof(my_effects) / sizeof(my_effects[0])))

static struct {
	unsigned blocks, padded, skipped, xruns, errors, max_us;
	int in_peak, out_peak;
	uint64_t total_us;
} st;

static int32_t pcm[BLOCK * 2];
static unsigned char raw[BLOCK * 8];

static void note(const char *fmt, ...)
{
	char line[256];
	struct timespec now;
	va_list ap;
	int n, fd;

	clock_gettime(CLOCK_MONOTONIC, &now);
	n = snprintf(line, sizeof(line), "%ld.%03ld ", (long)now.tv_sec, now.tv_nsec / 1000000);
	va_start(ap, fmt);
	n += vsnprintf(line + n, sizeof(line) - n - 1, fmt, ap);
	va_end(ap);
	if (n > (int)sizeof(line) - 2)
		n = sizeof(line) - 2;
	line[n++] = '\n';
	fd = open(LOG_PATH, O_WRONLY | O_CREAT | O_APPEND, 0644);
	if (fd >= 0) {
		if (lseek(fd, 0, SEEK_END) < 65536 && write(fd, line, n) != n)
			st.errors++;
		close(fd);
	}
}

static int64_t now_us(void)
{
	struct timespec t;

	clock_gettime(CLOCK_MONOTONIC, &t);
	return (int64_t)t.tv_sec * 1000000 + t.tv_nsec / 1000;
}

static int is_flat(const volatile int32_t *e)
{
	int i;

	for (i = 0; i < EFFECT_WORDS; i++)
		if (e[i] != (i < 6 ? 0 : i < 16 ? 12 : i < 36 ? 1 : i == 36 ? 3 : 0))
			return 0;
	return 1;
}

/* Fills only slots the user has never set. The settings file carries a checksum over these
 * values: never call this while the player loads it, and keep out while it is being saved. */
static void fill_user_slots(void)
{
	int i, k, last = -1;

	if (!is_flat(app_effects[16]) || app_effects[17][0] != 10)
		return;
	for (i = 0; i < MY_EFFECTS && !is_flat(app_effects[i]); i++)
		;
	if (i == MY_EFFECTS)
		return;
	for (i = 0; pthread_mutex_trylock(app_save_lock); i++) {
		if (i == 4)
			return;
		usleep(50000);
	}
	for (i = 0; i < MY_EFFECTS; i++) {
		if (!is_flat(app_effects[i]))
			continue;
		for (k = 0; k < EFFECT_WORDS; k++)
			app_effects[i][k] = my_effects[i][k];
		last = i;
	}
	if (last >= app_user_slots())
		app_set_user_slots(MY_EFFECTS, 1);
	pthread_mutex_unlock(app_save_lock);
	if (last >= 0)
		note("tuned effects put into empty user slots");
}

static void keep_effect_on_entry(void)
{
	const size_t page = 4096;
	void *start = (void *)(DAC_ENTRY & ~(page - 1));

	if (memcmp((const void *)DAC_ENTRY, dac_entry_stock, sizeof(dac_entry_stock)) ||
	    mprotect(start, page, PROT_READ | PROT_WRITE | PROT_EXEC)) {
		note("DAC mode still starts with Normal");
		return;
	}
	memcpy((void *)DAC_ENTRY, dac_entry_new, sizeof(dac_entry_new));
	mprotect(start, page, PROT_READ | PROT_EXEC);
	/* ARM cacheflush */
	syscall(0xf0002, DAC_ENTRY, DAC_ENTRY + sizeof(dac_entry_new), 0);
}

static snd_pcm_t *open_dac(unsigned rate, unsigned start, int quiet)
{
	snd_pcm_t *dac = NULL;
	snd_pcm_hw_params_t *hw = NULL;
	snd_pcm_sw_params_t *sw = NULL;
	int err;

	err = snd_pcm_open(&dac, "hw:0,0", SND_PCM_STREAM_PLAYBACK, 0);
	if (err < 0)
		return NULL;
	if (snd_pcm_hw_params_malloc(&hw) < 0 || snd_pcm_sw_params_malloc(&sw) < 0)
		goto fail;
	if ((err = snd_pcm_hw_params_any(dac, hw)) < 0 ||
	    (err = snd_pcm_hw_params_set_access(dac, hw, SND_PCM_ACCESS_RW_INTERLEAVED)) < 0 ||
	    (err = snd_pcm_hw_params_set_format(dac, hw, SND_PCM_FORMAT_S24_LE)) < 0 ||
	    (err = snd_pcm_hw_params_set_channels(dac, hw, 2)) < 0 ||
	    (err = snd_pcm_hw_params_set_rate(dac, hw, rate, 0)) < 0 ||
	    (err = snd_pcm_hw_params_set_period_size(dac, hw, DAC_PERIOD, 0)) < 0 ||
	    (err = snd_pcm_hw_params_set_buffer_size(dac, hw, DAC_FRAMES)) < 0 ||
	    (err = snd_pcm_hw_params(dac, hw)) < 0 ||
	    (err = snd_pcm_sw_params_current(dac, sw)) < 0 ||
	    (err = snd_pcm_sw_params_set_start_threshold(dac, sw, start)) < 0 ||
	    (err = snd_pcm_sw_params(dac, sw)) < 0 ||
	    (err = snd_pcm_prepare(dac)) < 0) {
		if (!quiet)
			note("dac setup failed at %u Hz: %d", rate, err);
		goto fail;
	}
	snd_pcm_hw_params_free(hw);
	snd_pcm_sw_params_free(sw);
	return dac;
fail:
	if (hw)
		snd_pcm_hw_params_free(hw);
	if (sw)
		snd_pcm_sw_params_free(sw);
	snd_pcm_close(dac);
	return NULL;
}

static int peak(int before)
{
	int i;

	for (i = 0; i < BLOCK * 2; i++) {
		int v = pcm[i] < 0 ? -pcm[i] : pcm[i];

		if (v > before)
			before = v;
	}
	return before;
}

static void unpack(const struct pl_jetpipe_info *in, size_t have)
{
	const int32_t *s24 = (const int32_t *)raw;
	const int16_t *s16 = (const int16_t *)raw;
	size_t i, n = have / (in->format == PL_JETPIPE_S24_LE ? 4 : 2);

	for (i = 0; i < n; i++)
		pcm[i] = in->format == PL_JETPIPE_S24_LE ?
			(int32_t)((uint32_t)s24[i] << 8) >> 8 : (int32_t)s16[i] * 256;
	memset(pcm + n, 0, sizeof(pcm) - n * sizeof(*pcm));
}

/* g_audio does not swap sides here: this kernel's cw_get_sw_state always returns 2. */
static void process(unsigned rate)
{
	int div;
	int64_t t = now_us();
	unsigned used;

	st.in_peak = peak(st.in_peak);
	div = app_process(rate, 24, pcm, sizeof(pcm));
	if (div != 1)
		st.errors++;
	used = now_us() - t;
	st.total_us += used;
	if (used > st.max_us)
		st.max_us = used;
	st.out_peak = peak(st.out_peak);
	st.blocks++;
}

static int play(snd_pcm_t *dac)
{
	snd_pcm_uframes_t done = 0;
	int tries = 0;

	while (done < BLOCK) {
		snd_pcm_sframes_t n = snd_pcm_writei(dac, pcm + done * 2, BLOCK - done);

		if (n > 0) {
			done += n;
			tries = 0;
			continue;
		}
		if (n == -EPIPE)
			st.xruns++;
		if (++tries > 5 || (n < 0 && snd_pcm_recover(dac, n, 1) < 0))
			return -1;
	}
	return 0;
}

static snd_pcm_sframes_t queued(snd_pcm_t *dac)
{
	snd_pcm_sframes_t avail;

	snd_pcm_hwsync(dac);
	avail = snd_pcm_avail_update(dac);
	return avail < 0 ? 0 : DAC_FRAMES - avail;
}

static int silent_block(size_t size)
{
	size_t i;

	for (i = 0; i < size; i++)
		if (raw[i])
			return 0;
	return 1;
}

static void stream(int fd, const struct pl_jetpipe_info *in)
{
	const size_t want = BLOCK * (in->format == PL_JETPIPE_S24_LE ? 8 : 4);
	/* g_audio delivers up to 0.3 s at once, so the DAC runs low just before each delivery.
	 * low: one read timeout plus a block. target: silence put in front of the first sound. */
	const snd_pcm_sframes_t low = in->rate / 50 + BLOCK;
	const snd_pcm_sframes_t target = (low + 2 * BLOCK - 1) / BLOCK * BLOCK;
	snd_pcm_sframes_t q, least = DAC_FRAMES;
	snd_pcm_t *dac = NULL;
	size_t have = 0;
	unsigned quiet = 0, silent = 0, lines = 0, next_line = 0, block_ms = BLOCK * 1000 / in->rate + 1;
	int tries, playing = 0, effect = -1;

	for (tries = 0; tries < 50 && !dac; tries++) {
		dac = open_dac(in->rate, target, tries);
		if (!dac)
			usleep(20000);
	}
	if (!dac) {
		/* Keep taking the audio: g_audio must never be left waiting on a full pipe. */
		note("dac unavailable at %u Hz, audio dropped", in->rate);
		while (read(fd, raw, want) >= 0 || errno == EINTR)
			;
		return;
	}
	fill_user_slots();
	app_rate = in->rate;
	app_reset_effect(in->rate, 1);
	app_change_effect(app_effect_index(), 1, 1, 1);
	memset(&st, 0, sizeof(st));
	note("start %u Hz format %u effect %d output %d trim %d", in->rate, in->format,
	     app_effect_index(), app_output_state(), app_trim());

	for (;;) {
		ssize_t n = read(fd, raw + have, want - have);

		if (n < 0 && errno == EINTR)
			continue;
		if (n < 0)
			break;
		have += n;
		if (have == want) {
			quiet = 0;
			silent = silent_block(want) ? silent + 1 : 0;
			q = playing ? queued(dac) : target;
			if (q < least)
				least = q;
			/* The two clocks differ slightly; take up the slack in silence. */
			if (st.blocks % 16 == 15) {
				int spare = silent > 16 && least > target + BLOCK;

				least = DAC_FRAMES;
				if (spare) {
					st.skipped++;
					st.blocks++;
					have = 0;
					continue;
				}
			}
			if (silent && q < target - BLOCK / 2) {
				st.padded++;
				memset(pcm, 0, sizeof(pcm));
				if (play(dac) < 0)
					break;
			}
		} else if (n > 0) {
			continue;
		} else {
			if (!playing) {
				if (have == 0 && ioctl(fd, PL_JETPIPE_WAIT) < 0 && errno != EINTR)
					break;
				continue;
			}
			if (queued(dac) > low)
				continue;
			quiet += block_ms;
			/* Paused: close the DAC, worker() opens it again. After drop and prepare alone its
			 * DMA would go on from the old place, and the next start be interrupted. */
			if (quiet > 100)
				break;
			st.padded++;
		}
		if (!playing) {
			memset(pcm, 0, sizeof(pcm));
			for (q = 0; q < target; q += BLOCK)
				if (play(dac) < 0)
					break;
		}
		unpack(in, have);
		have = 0;
		process(in->rate);
		if (play(dac) < 0) {
			note("dac write failed");
			break;
		}
		playing = 1;
		if (st.blocks >= next_line || (lines < 400 && effect != app_effect_index())) {
			effect = app_effect_index();
			/* Peaks are of 8388607 since the previous line. */
			note("block %u in %d out %d queued %ld effect %d reserve %d+%d volume %d output %d padded %u xruns %u",
			     st.blocks, st.in_peak, st.out_peak, (long)queued(dac), effect, app_reserve_effect,
			     app_reserve_eq, app_dac_volume, app_output_state(), st.padded, st.xruns);
			st.in_peak = st.out_peak = 0;
			next_line = st.blocks + (lines++ < 12 ? 4000 : 60000) / block_ms;
		}
	}
	snd_pcm_drop(dac);
	snd_pcm_close(dac);
	note("stop blocks %u padded %u skipped %u xruns %u errors %u avg %u us max %u us effect %d",
	     st.blocks, st.padded, st.skipped, st.xruns, st.errors,
	     st.blocks ? (unsigned)(st.total_us / st.blocks) : 0, st.max_us, app_effect_index());
}

static void *worker(void *arg)
{
	struct sched_param prio = { .sched_priority = 5 };
	struct pl_jetpipe_info in;
	int fd = (int)(intptr_t)arg;

	pthread_setschedparam(pthread_self(), SCHED_RR, &prio);
	for (;;) {
		if (ioctl(fd, PL_JETPIPE_INFO, &in) < 0) {
			usleep(100000);
			continue;
		}
		if (in.open && in.rate && in.channels == 2) {
			stream(fd, &in);
			usleep(5000);
		} else
			ioctl(fd, PL_JETPIPE_WAIT);
	}
	return NULL;
}

static int is_player(void)
{
	char exe[256];
	ssize_t n = readlink("/proc/self/exe", exe, sizeof(exe) - 1);
	unsigned i;

	if (n < 11)
		return 0;
	exe[n] = 0;
	if (strcmp(exe + n - 11, "/EmflashApp"))
		return 0;
	for (i = 0; i < sizeof(app_code) / sizeof(app_code[0]); i++)
		if (*(const volatile uint32_t *)app_code[i].addr != app_code[i].word)
			return 0;
	return 1;
}

static void __attribute__((constructor)) pljet_init(void)
{
	sigset_t all, old;
	pthread_attr_t attr;
	pthread_t tid;
	int fd;

	if (!is_player())
		return;
	unsetenv("LD_PRELOAD");
	fd = open("/dev/pl_jetpipe", O_RDONLY | O_CLOEXEC);
	if (fd < 0) {
		note("no pipe device: %d", errno);
		return;
	}
	keep_effect_on_entry();
	sigfillset(&all);
	pthread_sigmask(SIG_SETMASK, &all, &old);
	pthread_attr_init(&attr);
	pthread_attr_setdetachstate(&attr, PTHREAD_CREATE_DETACHED);
	pthread_attr_setstacksize(&attr, 256 * 1024);
	if (pthread_create(&tid, &attr, worker, (void *)(intptr_t)fd)) {
		note("no thread");
		close(fd);
	} else {
		note("ready");
	}
	pthread_attr_destroy(&attr);
	pthread_sigmask(SIG_SETMASK, &old, NULL);
}
