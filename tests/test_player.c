// SPDX-License-Identifier: GPL-2.0-only
/*
 * Off-device stage for libpljet.so: preloaded ahead of it into the real
 * EmflashApp under QEMU. Replaces main(), the pipe device and the sound card.
 *
 * TEST_IN, TEST_OUT: files. TEST_PLAN: "rate format output effect[+frame:effect]..."
 * TEST_FEED: "ppm gap_frame gap_ms gap_frame gap_ms next_frame next_rate next_format",
 * a host clock error, two pauses and a change of format. Host, g_audio and DAC then share a
 * virtual clock: g_audio hands over 49152 USB bytes at a time through a 4096-frame pipe.
 * The player starts with its factory settings. TEST_SET="offset:value ..." changes 32-bit
 * words of user_setting before anything else runs.
 * TEST_ENTER=frame: at that frame, run what the player runs when DAC mode is entered.
 * TEST_VOLUME=0-140: headphone volume; the player then reserves headroom for the effect and
 * raises the DAC volume by the same amount, as it does on the device.
 * TEST_SLOTS=file: the first 18 effects as they are at the end, then the slot count.
 * TEST_NODAC=1 keeps the sound card busy for good.
 * TEST_DIRECT=1 skips pljet's thread and calls the player's processing directly.
 */
#include <alsa/asoundlib.h>
#include <errno.h>
#include <fcntl.h>
#include <pthread.h>
#include <stdarg.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/syscall.h>
#include <unistd.h>

#include "pl_jetpipe.h"

#define PIPE_FD 777
#define MEM_FD 778
#define app_threads_init ((void (*)(void))0x92350)
#define app_init_effect ((void (*)(void))0x930e4)
#define app_set_index ((int (*)(int, int))0x89fd4)
#define app_change ((void (*)(int, int, int, int))0x92e50)
#define app_reset ((void (*)(unsigned, int))0x93510)
#define app_process ((int (*)(unsigned, int, int32_t *, unsigned))0x4f318)

static pthread_mutex_t lock = PTHREAD_MUTEX_INITIALIZER;
static pthread_cond_t cond = PTHREAD_COND_INITIALIZER;
static int ready, finished, closed_dac, gen = 1, seen, pcm_opens;
static unsigned rate, format, frames_out;
static unsigned char *in;
static size_t in_size, in_pos;
static FILE *out;
static struct { unsigned frame; int effect; } change[8];
static int changes, next_change;
static int timed, ppm, started, broke, empties, lowest = 1 << 30, highest, threshold, buffer_frames, period_frames;
static unsigned gap_frame[2], next_frame, next_rate, next_format;
static int gap_ms[2];
static double held, clock_s, start_s;
static unsigned enter_at;
static size_t start_frame, arrived, most_waiting;

static void advance(double seconds)
{
	clock_s += seconds;
	if (!started)
		return;
	held -= seconds * rate;
	if (held < lowest)
		lowest = held;
	if (held <= 0) {
		held = 0;
		started = 0;
		broke = 1;
		empties++;
	}
}

static size_t wide(void)
{
	return format == PL_JETPIPE_S24_LE ? 8 : 4;
}

/* End of the block g_audio is collecting; 24-bit USB samples take three bytes. */
static size_t next_chunk(void)
{
	size_t end = next_frame ? next_frame : in_size / wide();
	size_t at = arrived + 49152 / (format == PL_JETPIPE_S24_LE ? 6 : 4);

	return at < end ? at : end;
}

static double sent_at(size_t frame)
{
	double t = start_s + (frame - start_frame) / (rate * (1 + ppm / 1e6));
	int k;

	for (k = 0; k < 2; k++)
		if (gap_ms[k] && frame > gap_frame[k])
			t += gap_ms[k] / 1000.0;
	return t;
}

static size_t piped(void)
{
	size_t at = in_pos / wide();

	while (arrived < next_chunk() && sent_at(next_chunk()) <= clock_s)
		arrived = next_chunk();
	if ((arrived - at) * wide() / 32768 > most_waiting)
		most_waiting = (arrived - at) * wide() / 32768;
	return arrived - at < 4096 ? arrived - at : 4096;
}

int open(const char *path, int flags, ...)
{
	va_list ap;
	int mode;

	va_start(ap, flags);
	mode = va_arg(ap, int);
	va_end(ap);
	if (!strcmp(path, "/dev/pl_jetpipe"))
		return getenv("TEST_DIRECT") ? (errno = ENOENT, -1) : PIPE_FD;
	if (!strcmp(path, "/dev/shm/pljet.log"))
		path = getenv("TEST_LOG");
	if (!strcmp(path, "/dev/mem"))
		return MEM_FD;
	return syscall(SYS_openat, AT_FDCWD, path, flags, mode);
}

/* EQGenCoeff_int mutes the equalizer unless this Telechips register reads 8. */
void *mmap(void *at, size_t size, int prot, int flags, int fd, off_t offset)
{
	static uint32_t chip[1024] = { [3] = 8 };

	if (fd == MEM_FD)
		return (uint32_t)offset == 0x76067000 ? chip : MAP_FAILED;
	return (void *)syscall(SYS_mmap2, at, size, prot, flags, fd, offset >> 12);
}

int munmap(void *at, size_t size)
{
	return size == 0x14 ? 0 : syscall(SYS_munmap, at, size);
}

int close(int fd)
{
	return fd == MEM_FD ? 0 : syscall(SYS_close, fd);
}

int ioctl(int fd, unsigned long cmd, ...)
{
	va_list ap;
	void *arg;

	va_start(ap, cmd);
	arg = va_arg(ap, void *);
	va_end(ap);
	if (fd != PIPE_FD)
		return syscall(SYS_ioctl, fd, cmd, arg);
	pthread_mutex_lock(&lock);
	if (cmd == PL_JETPIPE_INFO) {
		struct pl_jetpipe_info *i = arg;

		memset(i, 0, sizeof(*i));
		i->gen = seen = gen;
		i->open = ready && !finished;
		if (i->open) {
			i->rate = rate;
			i->format = format;
			i->channels = 2;
		}
	} else {
		while (gen == seen && (!ready || (!timed && in_pos == in_size)))
			pthread_cond_wait(&cond, &lock);
	}
	pthread_mutex_unlock(&lock);
	return 0;
}

ssize_t read(int fd, void *buf, size_t n)
{
	size_t left;

	if (fd != PIPE_FD)
		return syscall(SYS_read, fd, buf, n);
	pthread_mutex_lock(&lock);
	left = in_size - in_pos;
	if (timed) {
		if (next_frame && in_pos / wide() >= next_frame) {
			start_frame = arrived = next_frame;
			start_s = clock_s;
			rate = next_rate;
			format = next_format;
			in_pos = next_frame * wide();
			next_frame = 0;
			started = 0;
			held = 0;
			gen++;
		} else if (left) {
			size_t have = piped();

			/* The driver's read gives up after one to two 10 ms ticks. */
			if (!have && sent_at(next_chunk()) > clock_s + 0.015) {
				advance(0.015);
				pthread_mutex_unlock(&lock);
				return 0;
			}
			if (!have) {
				advance(sent_at(next_chunk()) - clock_s + 1e-6);
				have = piped();
			}
			if (n > have * wide())
				n = have * wide();
		}
	}
	if (gen != seen || !left) {
		if (!left && !finished) {
			finished = 1;
			gen++;
			if (getenv("TEST_NODAC")) {
				closed_dac = 1;
				pthread_cond_broadcast(&cond);
			}
		}
		pthread_mutex_unlock(&lock);
		errno = ESTALE;
		return -1;
	}
	if (n > 4096)
		n = 4096;
	if (n > left)
		n = left;
	memcpy(buf, in + in_pos, n);
	in_pos += n;
	pthread_mutex_unlock(&lock);
	return n;
}

int snd_pcm_open(snd_pcm_t **p, const char *name, snd_pcm_stream_t s, int mode)
{
	if (strcmp(name, "hw:0,0") || pcm_opens++ == 0 || getenv("TEST_NODAC"))
		return -EBUSY;
	*p = (snd_pcm_t *)&frames_out;
	return 0;
}
int snd_pcm_hw_params_malloc(snd_pcm_hw_params_t **p) { *p = malloc(16); return 0; }
int snd_pcm_sw_params_malloc(snd_pcm_sw_params_t **p) { *p = malloc(16); return 0; }
void snd_pcm_hw_params_free(snd_pcm_hw_params_t *p) { free(p); }
void snd_pcm_sw_params_free(snd_pcm_sw_params_t *p) { free(p); }
/* Limits of hw:0,0 while cw_ioctl/usbdac is 1, from the PL kernel image (0xc04527f0). */
int snd_pcm_hw_params_any(snd_pcm_t *p, snd_pcm_hw_params_t *h) { return 0; }
int snd_pcm_hw_params_set_access(snd_pcm_t *p, snd_pcm_hw_params_t *h, snd_pcm_access_t a) { return a == SND_PCM_ACCESS_RW_INTERLEAVED ? 0 : -EINVAL; }
int snd_pcm_hw_params_set_format(snd_pcm_t *p, snd_pcm_hw_params_t *h, snd_pcm_format_t f) { return f == SND_PCM_FORMAT_S24_LE ? 0 : -EINVAL; }
int snd_pcm_hw_params_set_channels(snd_pcm_t *p, snd_pcm_hw_params_t *h, unsigned c) { return c == 2 ? 0 : -EINVAL; }
int snd_pcm_hw_params_set_rate(snd_pcm_t *p, snd_pcm_hw_params_t *h, unsigned r, int d) { return r == rate && (r == 44100 || r == 48000 || r == 96000 || r == 192000) ? 0 : -EINVAL; }
int snd_pcm_hw_params_set_period_size(snd_pcm_t *p, snd_pcm_hw_params_t *h, snd_pcm_uframes_t n, int d) { period_frames = n; return n * 8 >= 128 && n * 8 <= 16384 ? 0 : -EINVAL; }
int snd_pcm_hw_params_set_buffer_size(snd_pcm_t *p, snd_pcm_hw_params_t *h, snd_pcm_uframes_t n) { buffer_frames = n; return n * 8 <= 65536 && n % period_frames == 0 && n / period_frames >= 2 && n / period_frames <= 4 ? 0 : -EINVAL; }
int snd_pcm_hw_params(snd_pcm_t *p, snd_pcm_hw_params_t *h) { return 0; }
int snd_pcm_sw_params_current(snd_pcm_t *p, snd_pcm_sw_params_t *s) { return 0; }
int snd_pcm_sw_params_set_start_threshold(snd_pcm_t *p, snd_pcm_sw_params_t *s, snd_pcm_uframes_t n) { threshold = n; return 0; }
int snd_pcm_sw_params(snd_pcm_t *p, snd_pcm_sw_params_t *s) { return 0; }
int snd_pcm_prepare(snd_pcm_t *p) { return 0; }
int snd_pcm_drop(snd_pcm_t *p) { held = 0; started = 0; return 0; }
int snd_pcm_hwsync(snd_pcm_t *p) { return 0; }
snd_pcm_sframes_t snd_pcm_avail_update(snd_pcm_t *p) { return buffer_frames - (long)held; }
int snd_pcm_recover(snd_pcm_t *p, int e, int s) { return e == -EPIPE ? 0 : e; }

/* The end of SCN_MODE_USBDAC_process, after the gadget has been switched on. */
static void __attribute__((naked)) enter_dac_mode(void)
{
	__asm__("push {r4, lr}\n\tmovw ip, #0x6d80\n\tmovt ip, #0x2\n\tbx ip");
}

static void reserve_headroom(int volume)
{
	int (*adjust)(int, int, int) = (int (*)(int, int, int))0x926f0;
	short left, right;
	int tenth_db = volume * 5 - 700, up;

	adjust(1, tenth_db, 0);
	up = adjust(0, tenth_db, 0) - tenth_db;
	((void (*)(short *, short *))0x1158ac)(&left, &right);
	fprintf(stderr, "headroom steps %d %d, DAC volume raised %.1f dB\n", left, right, up / 10.0);
}

static void put(const void *buf, unsigned n)
{
	static int begun, reserved;
	unsigned i;

	/* The first silence goes out after the effect is set and before anything is processed. */
	if (getenv("TEST_VOLUME") && !reserved++)
		reserve_headroom(atoi(getenv("TEST_VOLUME")));
	/* Without the clock, ignore the silence that fills the DAC before the first sound. */
	for (i = 0; !begun && i < n * 2; i++)
		begun = timed || ((const int32_t *)buf)[i];
	if (!begun)
		return;
	fwrite(buf, 8, n, out);
	frames_out += n;
	while (next_change < changes && frames_out >= change[next_change].frame)
		app_set_index(change[next_change++].effect, 2);
	if (enter_at && frames_out >= enter_at) {
		enter_at = 0;
		enter_dac_mode();
	}
}

snd_pcm_sframes_t snd_pcm_writei(snd_pcm_t *p, const void *buf, snd_pcm_uframes_t n)
{
	static int calls;

	if (++calls == 5)
		return -EPIPE;
	if (n > 700)
		n = 700;
	if (timed) {
		int need = (int)n < period_frames ? (int)n : period_frames;

		if (broke) {
			broke = 0;
			return -EPIPE;
		}
		if (buffer_frames - held < need)
			advance((need - (buffer_frames - held)) / rate + 1e-6);
	}
	put(buf, n);
	if (timed) {
		held += n;
		if (held > buffer_frames)
			held = buffer_frames;
		if (held > highest)
			highest = held;
		if (held >= threshold)
			started = 1;
		/* Processing takes a quarter of real time here. */
		advance(n * 0.25 / rate);
	}
	return n;
}

int snd_pcm_close(snd_pcm_t *p)
{
	pthread_mutex_lock(&lock);
	if (in_pos < in_size) {
		pthread_mutex_unlock(&lock);
		return 0;
	}
	closed_dac = 1;
	pthread_cond_broadcast(&cond);
	pthread_mutex_unlock(&lock);
	return 0;
}

static void load(void)
{
	FILE *f;
	char *plan = getenv("TEST_PLAN"), *p;
	int effect, output, used, offset, value;

	((void (*)(void))0x8a8d0)(); /* setting_Initialize */
	for (p = getenv("TEST_SET"); p && sscanf(p, "%i:%i%n", &offset, &value, &used) == 2; p += used)
		*(int *)(0x1336230 + offset) = value;
	f = fopen(getenv("TEST_IN"), "rb");
	fseek(f, 0, SEEK_END);
	in_size = ftell(f);
	rewind(f);
	in = malloc(in_size);
	if (fread(in, 1, in_size, f) != in_size)
		exit(3);
	fclose(f);
	out = fopen(getenv("TEST_OUT"), "wb");
	if (sscanf(plan, "%u %u %d %d%n", &rate, &format, &output, &effect, &used) != 4)
		exit(3);
	for (p = plan + used; *p == '+' && changes < 8; p += used)
		if (sscanf(p, "+%u:%d%n", &change[changes].frame, &change[changes].effect, &used) == 2)
			changes++;
		else
			break;
	if (getenv("TEST_FEED"))
		timed = sscanf(getenv("TEST_FEED"), "%d %u %d %u %d %u %u %u", &ppm, &gap_frame[0], &gap_ms[0],
			       &gap_frame[1], &gap_ms[1], &next_frame, &next_rate, &next_format) == 8;
	if (getenv("TEST_ENTER"))
		enter_at = atoi(getenv("TEST_ENTER"));
	*(int *)(0x9d8268 + 0x40) = output;
	*(int *)(0x1336230 + 0x204) = effect;
	if (getenv("TEST_TRIM"))
		*(int *)0xd26968 = atoi(getenv("TEST_TRIM"));
	app_threads_init();
	app_init_effect();
	app_change(0x10, 1, 1, 1);
}

static void direct(void)
{
	static int32_t pcm[2048];
	size_t i, wide = format == PL_JETPIPE_S24_LE ? 4 : 2;

	*(unsigned *)0x109d95c = rate;
	app_reset(rate, 1);
	app_change(*(int *)(0x1336230 + 0x204), 1, 1, 1);
	for (; in_pos + 2048 * wide <= in_size; in_pos += 2048 * wide) {
		for (i = 0; i < 2048; i++) {
			if (wide == 4)
				pcm[i] = (int32_t)(((uint32_t *)(in + in_pos))[i] << 8) >> 8;
			else
				pcm[i] = ((int16_t *)(in + in_pos))[i] * 256;
		}
		app_process(rate, 24, pcm, sizeof(pcm));
		put(pcm, 1024);
	}
}

int __libc_start_main(int (*main_fn)(void), int argc, char **argv, void *a, void *b, void *c, void *d)
{
	fprintf(stderr, "LD_PRELOAD for children: %s\n", getenv("LD_PRELOAD") ? "still set" : "cleared");
	load();
	if (getenv("TEST_DIRECT")) {
		direct();
	} else {
		usleep(50000);
		pthread_mutex_lock(&lock);
		ready = 1;
		gen++;
		pthread_cond_broadcast(&cond);
		while (!closed_dac)
			pthread_cond_wait(&cond, &lock);
		pthread_mutex_unlock(&lock);
		usleep(50000);
	}
	fclose(out);
	if (getenv("TEST_SLOTS")) {
		int count = ((int (*)(void))0x880a4)();
		FILE *f = fopen(getenv("TEST_SLOTS"), "wb");

		fwrite((void *)(0x1336230 + 0x20c), 156, 18, f);
		fwrite(&count, 4, 1, f);
		fclose(f);
	}
	fprintf(stderr, "frames out %u, dac opens %d", frames_out, pcm_opens);
	if (timed)
		fprintf(stderr, ", queue %d-%d, ran empty %d, waiting %u", lowest, highest, empties, (unsigned)most_waiting);
	fprintf(stderr, "\n");
	_exit(0);
}
