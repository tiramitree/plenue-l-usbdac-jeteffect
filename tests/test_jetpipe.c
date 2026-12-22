// SPDX-License-Identifier: GPL-2.0-only
/*
 * Runs pl_jetpipe.c on a PC against the PCM functions cut from the 3.4.35-tcc
 * source (pcm_functions.inc). Locks are error-checking, threads are real.
 */
#define _GNU_SOURCE
#include <assert.h>
#include <errno.h>
#include <pthread.h>
#include <stdatomic.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>

typedef uint32_t __u32;
typedef unsigned long snd_pcm_uframes_t;
typedef long snd_pcm_sframes_t;
#define __user
#define __init __attribute__((unused))
#define __exit __attribute__((unused))
#define __force
#define _IOR(a, b, c) (((a) << 8) | (b))
#define _IO(a, b) (((a) << 8) | (b))
#define ERESTARTSYS 512
#define HZ 100
#define jiffies ((unsigned long)(now_ms() / 10))
#include <fcntl.h>

static long long now_ms(void)
{
	struct timespec t;

	clock_gettime(CLOCK_MONOTONIC, &t);
	return t.tv_sec * 1000LL + t.tv_nsec / 1000000;
}

struct mutex { pthread_mutex_t m; };
#define DEFINE_MUTEX(n) struct mutex n = { PTHREAD_ERRORCHECK_MUTEX_INITIALIZER_NP }
#define mutex_lock(l) assert(!pthread_mutex_lock(&(l)->m))
#define mutex_unlock(l) assert(!pthread_mutex_unlock(&(l)->m))

typedef struct { pthread_mutex_t m; pthread_cond_t c; unsigned seq; } wait_queue_head_t;
#define DECLARE_WAIT_QUEUE_HEAD(n) wait_queue_head_t n = { PTHREAD_MUTEX_INITIALIZER, PTHREAD_COND_INITIALIZER, 0 }
static void wake_up(wait_queue_head_t *q)
{
	pthread_mutex_lock(&q->m);
	q->seq++;
	pthread_cond_broadcast(&q->c);
	pthread_mutex_unlock(&q->m);
}
#define wake_up_interruptible wake_up
static unsigned wq_seq(wait_queue_head_t *q)
{
	pthread_mutex_lock(&q->m);
	unsigned s = q->seq;
	pthread_mutex_unlock(&q->m);
	return s;
}
static int wq_wait(wait_queue_head_t *q, unsigned seq, long ms)
{
	struct timespec t;
	int err = 0;

	clock_gettime(CLOCK_REALTIME, &t);
	t.tv_nsec += (ms % 1000) * 1000000;
	t.tv_sec += ms / 1000 + t.tv_nsec / 1000000000;
	t.tv_nsec %= 1000000000;
	pthread_mutex_lock(&q->m);
	while (q->seq == seq && !err)
		err = pthread_cond_timedwait(&q->c, &q->m, &t);
	pthread_mutex_unlock(&q->m);
	return err;
}
#define wait_event_interruptible_timeout(q, cond, left) ({ \
	long _end = now_ms() + (left) * 10, _l; \
	for (;;) { unsigned _s = wq_seq(&q); \
		_l = (_end - now_ms() + 9) / 10; \
		if (cond) { if (_l < 1) _l = 1; break; } \
		if (_l <= 0) { _l = 0; break; } \
		wq_wait(&q, _s, _l * 10); } _l; })
#define wait_event_interruptible(q, cond) ({ for (;;) { unsigned _s = wq_seq(&q); if (cond) break; wq_wait(&q, _s, 1000); } 0; })

typedef struct { atomic_int v; } atomic_t;
#define ATOMIC_INIT(x) { x }
#define atomic_inc_return(a) (atomic_fetch_add(&(a)->v, 1) + 1)
#define atomic_dec(a) atomic_fetch_sub(&(a)->v, 1)
#define msecs_to_jiffies(ms) (((ms) + 9) / 10)
#define min(a, b) ((a) < (b) ? (a) : (b))
#define max(a, b) ((a) > (b) ? (a) : (b))
#define min_t(t, a, b) ((t)(a) < (t)(b) ? (t)(a) : (t)(b))
#define copy_to_user(a, b, n) (memcpy(a, b, n), 0)
#define copy_from_user(a, b, n) (memcpy(a, b, n), 0)
#define module_param(a, b, c)
#define module_init(x)
#define module_exit(x)
#define MODULE_LICENSE(x)
#define MODULE_DESCRIPTION(x)
#define THIS_MODULE 0

/* One worker thread per delayed_work, started by the first schedule. */
struct work_struct { int x; };
struct delayed_work { void (*fn)(struct work_struct *); pthread_mutex_t m, run; long long due; int threaded; };
#define DECLARE_DELAYED_WORK(n, f) struct delayed_work n = { f, PTHREAD_MUTEX_INITIALIZER, PTHREAD_MUTEX_INITIALIZER, 0, 0 }
static void *work_thread(void *arg)
{
	struct delayed_work *w = arg;

	for (;;) {
		int go;

		usleep(1000);
		pthread_mutex_lock(&w->run);
		pthread_mutex_lock(&w->m);
		go = w->due && now_ms() >= w->due;
		if (go)
			w->due = 0;
		pthread_mutex_unlock(&w->m);
		if (go)
			w->fn(NULL);
		pthread_mutex_unlock(&w->run);
	}
	return NULL;
}
static void schedule_delayed_work(struct delayed_work *w, long ticks)
{
	pthread_t t;

	pthread_mutex_lock(&w->m);
	if (!w->due)
		w->due = now_ms() + ticks * 10;
	if (!w->threaded++)
		pthread_create(&t, NULL, work_thread, w);
	pthread_mutex_unlock(&w->m);
}
static void cancel_delayed_work_sync(struct delayed_work *w)
{
	pthread_mutex_lock(&w->run);
	pthread_mutex_lock(&w->m);
	w->due = 0;
	pthread_mutex_unlock(&w->m);
	pthread_mutex_unlock(&w->run);
}

enum { SNDRV_PCM_STATE_OPEN, SNDRV_PCM_STATE_SETUP, SNDRV_PCM_STATE_PREPARED, SNDRV_PCM_STATE_RUNNING, SNDRV_PCM_STATE_XRUN,
	SNDRV_PCM_STATE_DRAINING, SNDRV_PCM_STATE_PAUSED, SNDRV_PCM_STATE_SUSPENDED, SNDRV_PCM_STATE_DISCONNECTED };
enum { SNDRV_PCM_STREAM_PLAYBACK, SNDRV_PCM_STREAM_CAPTURE };
enum { SNDRV_PCM_TRIGGER_STOP, SNDRV_PCM_TRIGGER_START };
#define SNDRV_PCM_ACCESS_RW_INTERLEAVED 3
#define SNDRV_PCM_INFO_INTERLEAVED 1
#define SNDRV_PCM_INFO_BLOCK_TRANSFER 2
#define SNDRV_PCM_INFO_MMAP 4
#define SNDRV_PCM_INFO_MMAP_VALID 8
#define SNDRV_PCM_INFO_BATCH 16
#define SNDRV_PCM_FMTBIT_S16_LE 4
#define SNDRV_PCM_FMTBIT_S24_LE 64
#define SNDRV_PCM_RATE_CONTINUOUS 1
#define SNDRV_PCM_RATE_8000_192000 2
#define SNDRV_PCM_POS_XRUN ((snd_pcm_uframes_t)-1)
#define SNDRV_PCM_TSTAMP_ENABLE 1
#define XRUN_DEBUG_LOG 1
#define XRUN_DEBUG_PERIODUPDATE 1
#define XRUN_DEBUG_HWPTRUPDATE 1
#define XRUN_DEBUG_JIFFIESCHECK 1
#define xrun_debug(a, b) 1
#define xrun_log(a, b, c)
#define xrun_log_show(a)
#define snd_pcm_debug_name(a, b, c) ((b)[0] = 0)
#define printk_ratelimit() 1
#define KERN_ERR
static atomic_int complaints, xruns;
#define snd_printd(...) do { if (strstr(#__VA_ARGS__, "_update:") == NULL) { complaints++; fprintf(stderr, __VA_ARGS__); } } while (0)
#define hw_ptr_error(ss, ...) do { complaints++; fprintf(stderr, __VA_ARGS__); } while (0)
#define snd_BUG_ON(x) ({ int _b = !!(x); assert(!_b); _b; })
#define PCM_RUNTIME_CHECK(s) (!(s) || !(s)->runtime)

struct snd_pcm_hardware { unsigned info; unsigned long long formats; unsigned rates, rate_min, rate_max, channels_min, channels_max;
	size_t buffer_bytes_max, period_bytes_min, period_bytes_max; unsigned periods_min, periods_max; };
struct st { int state; snd_pcm_uframes_t hw_ptr; struct timespec tstamp; };
struct ctl { snd_pcm_uframes_t appl_ptr, avail_min; };
struct snd_pcm_substream;
struct snd_pcm_runtime { struct snd_pcm_hardware hw; struct st *status, s_; struct ctl *control, c_;
	snd_pcm_uframes_t avail_max, hw_ptr_base, hw_ptr_interrupt, buffer_size, period_size, boundary, min_align, silence_size, start_threshold, stop_threshold, twake;
	unsigned long hw_ptr_jiffies, hw_ptr_buffer_jiffies; snd_pcm_sframes_t delay;
	unsigned rate, channels, access, no_period_wakeup, tstamp_mode; int format; char *dma_area; wait_queue_head_t sleep, tsleep;
	void (*transfer_ack_begin)(struct snd_pcm_substream *), (*transfer_ack_end)(struct snd_pcm_substream *); void *fasync; };
struct snd_pcm_hw_params { size_t bytes; };
struct snd_pcm_ops { int (*open)(struct snd_pcm_substream *), (*close)(struct snd_pcm_substream *); void *ioctl;
	int (*hw_params)(struct snd_pcm_substream *, struct snd_pcm_hw_params *), (*hw_free)(struct snd_pcm_substream *), (*prepare)(struct snd_pcm_substream *), (*trigger)(struct snd_pcm_substream *, int);
	snd_pcm_uframes_t (*pointer)(struct snd_pcm_substream *);
	int (*copy)(struct snd_pcm_substream *, int, unsigned long, void *, snd_pcm_uframes_t), (*ack)(struct snd_pcm_substream *); void *page; };
struct snd_pcm_substream { struct snd_pcm_runtime *runtime; struct snd_pcm_ops *ops; int stream, f_flags, timer_running; void *timer; pthread_mutex_t lock; };
struct snd_pcm { char name[80]; };
struct snd_card { char driver[16], shortname[32], longname[80]; };
#define snd_pcm_stream_lock_irq(s) assert(!pthread_mutex_lock(&(s)->lock))
#define snd_pcm_stream_unlock_irq(s) assert(!pthread_mutex_unlock(&(s)->lock))
#define snd_pcm_stream_lock_irqsave(s, f) ((void)(f), snd_pcm_stream_lock_irq(s))
#define snd_pcm_stream_unlock_irqrestore(s, f) snd_pcm_stream_unlock_irq(s)
#define snd_pcm_running(s) ((s)->runtime->status->state == SNDRV_PCM_STATE_RUNNING)
#define snd_timer_interrupt(a, b)
#define kill_fasync(a, b, c)
#define snd_pcm_playback_silence(a, b)
#define snd_pcm_gettime(a, b)
#define snd_pcm_capture_avail snd_pcm_playback_avail
#define snd_pcm_drain_done(s)
#define frames_to_bytes(r, n) ((size_t)(n) * ((r)->format == 6 ? 8 : 4))
#define bytes_to_frames(r, n) ((n) / ((r)->format == 6 ? 8 : 4))
#define params_buffer_bytes(p) ((p)->bytes)
#define snd_pcm_lib_ioctl NULL
#define snd_pcm_lib_get_vmalloc_page NULL
static int snd_pcm_lib_alloc_vmalloc_buffer(struct snd_pcm_substream *s, size_t n) { free(s->runtime->dma_area); s->runtime->dma_area = calloc(1, n); return 1; }
static int snd_pcm_lib_free_vmalloc_buffer(struct snd_pcm_substream *s) { free(s->runtime->dma_area); s->runtime->dma_area = NULL; return 0; }

struct inode { int x; };
struct file { int x; };
struct file_operations { int owner; int (*open)(struct inode *, struct file *), (*release)(struct inode *, struct file *);
	ssize_t (*read)(struct file *, char *, size_t, loff_t *); long (*unlocked_ioctl)(struct file *, unsigned, unsigned long); void *llseek; };
struct miscdevice { int minor; const char *name; const struct file_operations *fops; };
#define MISC_DYNAMIC_MINOR 255
#define no_llseek NULL
#define nonseekable_open(a, b) 0
#define misc_register(m) 0
#define misc_deregister(m)
#define snd_card_create(i, n, m, x, c) ((*(c) = calloc(1, sizeof(struct snd_card))), 0)
#define snd_card_free(x)
#define snd_card_register(x) 0
#define snd_pcm_new(c, n, d, p, q, r) ((*(r) = calloc(1, sizeof(struct snd_pcm))), 0)
static struct snd_pcm_ops *card_ops;
#define snd_pcm_set_ops(p, s, o) (card_ops = (o))

static void xrun(struct snd_pcm_substream *s) { xruns++; s->runtime->status->state = SNDRV_PCM_STATE_XRUN; s->ops->trigger(s, SNDRV_PCM_TRIGGER_STOP); }
static int snd_pcm_start(struct snd_pcm_substream *s)
{
	int err = s->ops->trigger(s, SNDRV_PCM_TRIGGER_START);

	s->runtime->hw_ptr_jiffies = jiffies;
	s->runtime->hw_ptr_buffer_jiffies = s->runtime->buffer_size * HZ / s->runtime->rate;
	s->runtime->status->state = SNDRV_PCM_STATE_RUNNING;
	return err;
}
typedef int (*transfer_f)(struct snd_pcm_substream *, unsigned, unsigned long, unsigned, snd_pcm_uframes_t);

/* wait_for_avail() below has the kernel's logic with the queue calls swapped for this file's. */
static snd_pcm_uframes_t snd_pcm_playback_avail(struct snd_pcm_runtime *runtime);
static int wait_for_avail(struct snd_pcm_substream *s, snd_pcm_uframes_t *availp)
{
	struct snd_pcm_runtime *r = s->runtime;

	for (;;) {
		unsigned seq = wq_seq(&r->tsleep);
		int late;

		*availp = snd_pcm_playback_avail(r);
		if (*availp >= r->twake)
			return 0;
		snd_pcm_stream_unlock_irq(s);
		late = wq_wait(&r->tsleep, seq, 3000);
		snd_pcm_stream_lock_irq(s);
		if (r->status->state != SNDRV_PCM_STATE_RUNNING)
			return -EPIPE;
		if (late)
			return -EIO;
	}
}

#include "pcm_functions.inc"
#define index jp_index
#include "pl_jetpipe.c"

static struct snd_pcm_substream ss = { .lock = PTHREAD_ERRORCHECK_MUTEX_INITIALIZER_NP };
static struct { unsigned rate; int format; long frames; int pause_every; } plan[] = {
	{ 44100, 2, 150000, 0 }, { 48000, 6, 150000, 3 }, { 192000, 6, 200000, 0 }, { 44100, 6, 100000, 2 }, { 96000, 2, 100000, 1 },
};
#define PLANS (int)(sizeof(plan) / sizeof(plan[0]))
static atomic_int stage = -1, writer_done;
static atomic_long got[8];

static uint32_t mark(int p, long i) { return plan[p].format == 6 ? (uint32_t)(i * 2654435761u) & 0xffffff : (uint16_t)(i * 40503u); }

static void *writer(void *arg)
{
	struct snd_pcm_runtime *r = ss.runtime;
	static char buf[8192 * 8];
	unsigned seed = 5;

	assert(!ss.ops->open(&ss));
	for (int p = 0; p < PLANS; p++) {
		size_t width = plan[p].format == 6 ? 8 : 4, bytes = 32768;
		struct snd_pcm_hw_params hw = { bytes };
		long at = 0;

		snd_pcm_stream_lock_irq(&ss);
		if (snd_pcm_running(&ss))
			ss.ops->trigger(&ss, SNDRV_PCM_TRIGGER_STOP);
		r->status->state = SNDRV_PCM_STATE_SETUP;
		snd_pcm_stream_unlock_irq(&ss);
		assert(ss.ops->hw_params(&ss, &hw) >= 0);
		r->rate = plan[p].rate; r->format = plan[p].format; r->channels = 2; r->access = SNDRV_PCM_ACCESS_RW_INTERLEAVED;
		r->buffer_size = bytes / width; r->period_size = 8192 / width; r->min_align = 1;
		r->boundary = r->buffer_size * 8; r->control->avail_min = r->period_size;
		r->start_threshold = 1; r->stop_threshold = r->buffer_size;
		assert(!ss.ops->prepare(&ss));
		snd_pcm_stream_lock_irq(&ss);
		r->status->hw_ptr = r->control->appl_ptr = r->hw_ptr_base = r->hw_ptr_interrupt = 0;
		r->status->state = SNDRV_PCM_STATE_PREPARED;
		snd_pcm_stream_unlock_irq(&ss);
		stage = p;
		for (int k = 1; at < plan[p].frames; k++) {
			long n = 1 + rand_r(&seed) % 3000, i;

			if (n > plan[p].frames - at)
				n = plan[p].frames - at;
			for (i = 0; i < n * 2; i++)
				if (width == 8) ((uint32_t *)buf)[i] = mark(p, at * 2 + i);
				else ((uint16_t *)buf)[i] = mark(p, at * 2 + i);
			i = snd_pcm_lib_write(&ss, buf, n);
			if (i != n) { fprintf(stderr, "plan %d write %ld -> %ld\n", p, n, i); abort(); }
			at += n;
			if (plan[p].pause_every && k % (plan[p].pause_every * 10) == 0)
				usleep(60000);
		}
		while (got[p] < plan[p].frames - 1)
			usleep(1000);
	}
	snd_pcm_stream_lock_irq(&ss);
	ss.ops->trigger(&ss, SNDRV_PCM_TRIGGER_STOP);
	r->status->state = SNDRV_PCM_STATE_SETUP;
	snd_pcm_stream_unlock_irq(&ss);
	ss.ops->hw_free(&ss);
	writer_done = 1;
	ss.ops->close(&ss);
	return arg;
}

/* g_audio's side while nobody reads: 170 ms blocks at 48 kHz. Returns the longest write in ms, -1 if one failed. */
static long unread_writes(int blocks)
{
	static char buf[8192 * 8];
	long worst = 0;

	for (int k = 0; k < blocks; k++) {
		long long t = now_ms();

		if (snd_pcm_lib_write(&ss, buf, 8192) != 8192)
			return -1;
		if (now_ms() - t > worst)
			worst = now_ms() - t;
	}
	return worst;
}

static void open_unread(void)
{
	struct snd_pcm_runtime *r = ss.runtime;
	struct snd_pcm_hw_params hw = { 32768 };

	assert(!ss.ops->open(&ss));
	assert(ss.ops->hw_params(&ss, &hw) >= 0);
	r->rate = 48000; r->format = 6; r->buffer_size = 4096; r->period_size = 1024; r->boundary = 32768; r->control->avail_min = 1024;
	r->stop_threshold = 4096;
	assert(!ss.ops->prepare(&ss));
	r->status->hw_ptr = r->control->appl_ptr = r->hw_ptr_base = r->hw_ptr_interrupt = 0;
	r->status->state = SNDRV_PCM_STATE_PREPARED;
}

static void close_unread(void)
{
	snd_pcm_stream_lock_irq(&ss);
	ss.ops->trigger(&ss, SNDRV_PCM_TRIGGER_STOP);
	ss.runtime->status->state = SNDRV_PCM_STATE_SETUP;
	snd_pcm_stream_unlock_irq(&ss);
	ss.ops->hw_free(&ss);
	ss.ops->close(&ss);
}

static void nobody_reads(void)
{
	long first, later, drained, stuck;
	unsigned kept = dropped;

	open_unread();
	first = unread_writes(1);
	later = unread_writes(4);
	close_unread();
	assert(first >= 0 && first < 500 && later >= 0 && later < 200);
	drain = 1;
	open_unread();
	drained = unread_writes(4);
	close_unread();
	drain = 0;
	assert(drained >= 0 && drained < 200);
	stale_ms = 1 << 30;
	open_unread();
	stuck = unread_writes(1);
	close_unread();
	stale_ms = 200;
	assert(stuck == -1);
	printf("dropped while being read: %u\n", kept);
	printf("nobody reading: first write %ld ms, later %ld ms; draining %ld ms; without the release a write fails after the full timeout\n", first, later, drained);
	assert(!kept);
}

int main(void)
{
	struct snd_pcm_runtime r = { .sleep = { PTHREAD_MUTEX_INITIALIZER, PTHREAD_COND_INITIALIZER, 0 }, .tsleep = { PTHREAD_MUTEX_INITIALIZER, PTHREAD_COND_INITIALIZER, 0 } };
	struct file f, f2;
	struct inode ino;
	pthread_t t;
	unsigned seed = 9;
	long empty = 0, stale = 0;
	static char buf[65536];
	struct pl_jetpipe_info in;

	assert(!jp_init());
	r.status = &r.s_; r.control = &r.c_;
	ss.runtime = &r; ss.ops = card_ops;
	assert(!jp_fops.open(&ino, &f) && reader == 1);
	assert(jp_fops.open(&ino, &f2) == -EBUSY && reader == 1);
	pthread_create(&t, NULL, writer, NULL);
	for (;;) {
		assert(!jp_fops.unlocked_ioctl(&f, PL_JETPIPE_INFO, (unsigned long)&in));
		if (!in.open || !in.rate) {
			if (writer_done)
				break;
			jp_fops.unlocked_ioctl(&f, PL_JETPIPE_WAIT, 0);
			continue;
		}
		int p = stage;
		size_t width = in.format == 6 ? 8 : 4;
		while (p < 0 || plan[p].rate != in.rate || plan[p].format != (int)in.format) {
			usleep(100);
			p = stage;
		}
		for (;;) {
			size_t want = width * (1 + rand_r(&seed) % 1500);
			ssize_t n = jp_fops.read(&f, buf, want, NULL);

			if (n < 0) { assert(n == -ESTALE); stale++; break; }
			assert(n % width == 0);
			if (!n) { empty++; continue; }
			for (size_t i = 0; i < n / (width / 2); i++) {
				uint32_t v = width == 8 ? ((uint32_t *)buf)[i] : ((uint16_t *)buf)[i];
				if (v != mark(p, got[p] * 2 + i)) { fprintf(stderr, "plan %d frame %ld differs\n", p, got[p] + (long)i / 2); abort(); }
			}
			got[p] += n / width;
			if (rand_r(&seed) % 40 == 0)
				usleep(rand_r(&seed) % 30000);
		}
	}
	pthread_join(t, NULL);
	jp_fops.release(&ino, &f);
	assert(reader == 0 && !jp_fops.open(&ino, &f));
	for (int p = 0; p < PLANS; p++) {
		printf("%6u Hz %s: %ld of %ld frames in order\n", plan[p].rate, plan[p].format == 6 ? "24-bit" : "16-bit", (long)got[p], plan[p].frames);
		assert(got[p] == plan[p].frames - 1);
	}
	int noise = complaints, lost = xruns;
	nobody_reads();
	printf("idle reads %ld, restarts %ld, underruns %d, kernel complaints %d\n", empty, stale, lost, noise);
	return lost || noise;
}
