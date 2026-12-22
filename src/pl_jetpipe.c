// SPDX-License-Identifier: GPL-2.0-only
/*
 * Playback-only ALSA card whose clock is its reader.
 *
 * g_audio writes USB PCM to pcmC1D0p; EmflashApp reads it from /dev/pl_jetpipe.
 * The hardware pointer moves only when data is read, so back-pressure from the
 * real DAC still reaches g_audio and its own rate correction keeps working.
 *
 * g_audio unloads without waiting for a write in progress, so a write must never
 * stay blocked: audio nobody takes for stale_ms, or any audio while drain is set,
 * is thrown away.
 */
#include <linux/fs.h>
#include <linux/miscdevice.h>
#include <linux/module.h>
#include <linux/mutex.h>
#include <linux/sched.h>
#include <linux/uaccess.h>
#include <linux/wait.h>
#include <linux/workqueue.h>
#include <sound/core.h>
#include <sound/initval.h>
#include <sound/pcm.h>
#include <sound/pcm_params.h>

#include "pl_jetpipe.h"

static int index = 1;
module_param(index, int, 0444);
static int reader;
module_param(reader, int, 0444);
static int timeout_ms = 10;
module_param(timeout_ms, int, 0644);
static int stale_ms = 200;
module_param(stale_ms, int, 0644);
static int drain;
module_param(drain, int, 0644);
static unsigned int dropped;
module_param(dropped, uint, 0444);

static struct snd_card *jp_card;
static DEFINE_MUTEX(jp_lock);
static DECLARE_WAIT_QUEUE_HEAD(jp_wait);
static atomic_t jp_users = ATOMIC_INIT(0);
static struct snd_pcm_substream *jp_ss;
static snd_pcm_uframes_t jp_done;
static snd_pcm_uframes_t jp_in_period;
static int jp_configured;
static int jp_running;
static unsigned int jp_gen = 1;
static unsigned int jp_seen;
static int jp_taken;
static int jp_stuck_ms;

#define JP_WATCH_MS 20
static void jp_watch(struct work_struct *work);
static DECLARE_DELAYED_WORK(jp_watch_work, jp_watch);

static const struct snd_pcm_hardware jp_hw = {
	.info = SNDRV_PCM_INFO_INTERLEAVED | SNDRV_PCM_INFO_BLOCK_TRANSFER |
		SNDRV_PCM_INFO_MMAP | SNDRV_PCM_INFO_MMAP_VALID |
		SNDRV_PCM_INFO_BATCH,
	.formats = SNDRV_PCM_FMTBIT_S16_LE | SNDRV_PCM_FMTBIT_S24_LE,
	.rates = SNDRV_PCM_RATE_CONTINUOUS | SNDRV_PCM_RATE_8000_192000,
	.rate_min = 8000,
	.rate_max = 384000,
	.channels_min = 2,
	.channels_max = 2,
	.buffer_bytes_max = 32768,
	.period_bytes_min = 1024,
	.period_bytes_max = 16384,
	.periods_min = 2,
	.periods_max = 32,
};

static void jp_changed(void)
{
	jp_gen++;
	wake_up_interruptible(&jp_wait);
}

static int jp_open(struct snd_pcm_substream *ss)
{
	ss->runtime->hw = jp_hw;
	mutex_lock(&jp_lock);
	jp_ss = ss;
	jp_configured = 0;
	jp_running = 0;
	jp_stuck_ms = 0;
	jp_changed();
	mutex_unlock(&jp_lock);
	schedule_delayed_work(&jp_watch_work, msecs_to_jiffies(JP_WATCH_MS));
	return 0;
}

static int jp_close(struct snd_pcm_substream *ss)
{
	cancel_delayed_work_sync(&jp_watch_work);
	mutex_lock(&jp_lock);
	jp_ss = NULL;
	jp_configured = 0;
	jp_running = 0;
	jp_changed();
	mutex_unlock(&jp_lock);
	return 0;
}

static int jp_hw_params(struct snd_pcm_substream *ss, struct snd_pcm_hw_params *hw)
{
	int err;

	mutex_lock(&jp_lock);
	jp_configured = 0;
	err = snd_pcm_lib_alloc_vmalloc_buffer(ss, params_buffer_bytes(hw));
	mutex_unlock(&jp_lock);
	return err;
}

static int jp_hw_free(struct snd_pcm_substream *ss)
{
	int err;

	mutex_lock(&jp_lock);
	jp_configured = 0;
	err = snd_pcm_lib_free_vmalloc_buffer(ss);
	mutex_unlock(&jp_lock);
	return err;
}

static int jp_prepare(struct snd_pcm_substream *ss)
{
	mutex_lock(&jp_lock);
	jp_done = 0;
	jp_in_period = 0;
	jp_configured = 1;
	jp_changed();
	mutex_unlock(&jp_lock);
	return 0;
}

static int jp_trigger(struct snd_pcm_substream *ss, int cmd)
{
	switch (cmd) {
	case SNDRV_PCM_TRIGGER_START:
		jp_running = 1;
		break;
	case SNDRV_PCM_TRIGGER_STOP:
		jp_running = 0;
		break;
	default:
		return -EINVAL;
	}
	wake_up_interruptible(&jp_wait);
	return 0;
}

static snd_pcm_uframes_t jp_pointer(struct snd_pcm_substream *ss)
{
	return jp_done % ss->runtime->buffer_size;
}

static int jp_ack(struct snd_pcm_substream *ss)
{
	wake_up_interruptible(&jp_wait);
	return 0;
}

static struct snd_pcm_ops jp_ops = {
	.open = jp_open,
	.close = jp_close,
	.ioctl = snd_pcm_lib_ioctl,
	.hw_params = jp_hw_params,
	.hw_free = jp_hw_free,
	.prepare = jp_prepare,
	.trigger = jp_trigger,
	.pointer = jp_pointer,
	.ack = jp_ack,
	.page = snd_pcm_lib_get_vmalloc_page,
};

/* One frame always stays queued so an idle host is a pause, not an underrun. */
static snd_pcm_uframes_t jp_avail(void)
{
	struct snd_pcm_runtime *rt;
	snd_pcm_sframes_t n;

	if (!jp_ss || !jp_configured)
		return 0;
	rt = jp_ss->runtime;
	snd_pcm_stream_lock_irq(jp_ss);
	n = jp_running ? rt->control->appl_ptr - jp_done : 0;
	snd_pcm_stream_unlock_irq(jp_ss);
	if (n < 0)
		n += rt->boundary;
	if (n < 1 || n > rt->buffer_size)
		return 0;
	return n - 1;
}

/* Caller holds jp_lock; n stays within the current period. */
static void jp_advance(struct snd_pcm_runtime *rt, snd_pcm_uframes_t n)
{
	snd_pcm_stream_lock_irq(jp_ss);
	jp_done += n;
	if (jp_done >= rt->boundary)
		jp_done -= rt->boundary;
	snd_pcm_stream_unlock_irq(jp_ss);
	jp_in_period += n;
	if (jp_in_period == rt->period_size) {
		jp_in_period = 0;
		snd_pcm_period_elapsed(jp_ss);
	}
}

static void jp_watch(struct work_struct *work)
{
	snd_pcm_uframes_t n;

	mutex_lock(&jp_lock);
	if (jp_taken || (jp_stuck_ms <= stale_ms && !jp_avail()))
		jp_stuck_ms = 0;
	else if (jp_stuck_ms <= stale_ms)
		jp_stuck_ms += JP_WATCH_MS;
	jp_taken = 0;
	if (drain || jp_stuck_ms > stale_ms)
		while ((n = jp_avail()) > 0) {
			struct snd_pcm_runtime *rt = jp_ss->runtime;

			n = min(n, rt->period_size - jp_in_period);
			jp_advance(rt, n);
			dropped += n;
		}
	mutex_unlock(&jp_lock);
	schedule_delayed_work(&jp_watch_work, msecs_to_jiffies(JP_WATCH_MS));
}

static int jp_ready(void)
{
	int ready;

	mutex_lock(&jp_lock);
	ready = jp_gen != jp_seen || jp_avail() > 0;
	mutex_unlock(&jp_lock);
	return ready;
}

static ssize_t jp_read(struct file *file, char __user *buf, size_t count, loff_t *ppos)
{
	long left = msecs_to_jiffies(timeout_ms) + 1;
	size_t copied = 0;

	while (copied < count) {
		struct snd_pcm_runtime *rt;
		snd_pcm_uframes_t n, off;
		size_t bytes = 0;

		mutex_lock(&jp_lock);
		if (jp_gen != jp_seen) {
			mutex_unlock(&jp_lock);
			return copied ? copied : -ESTALE;
		}
		n = jp_avail();
		if (n) {
			rt = jp_ss->runtime;
			off = jp_done % rt->buffer_size;
			n = min_t(snd_pcm_uframes_t, n, bytes_to_frames(rt, count - copied));
			n = min(n, rt->period_size - jp_in_period);
			n = min(n, rt->buffer_size - off);
			if (!n) {
				mutex_unlock(&jp_lock);
				break;
			}
			bytes = frames_to_bytes(rt, n);
			if (copy_to_user(buf + copied, rt->dma_area + frames_to_bytes(rt, off), bytes)) {
				mutex_unlock(&jp_lock);
				return copied ? copied : -EFAULT;
			}
			jp_taken = 1;
			jp_advance(rt, n);
		}
		mutex_unlock(&jp_lock);
		if (bytes) {
			copied += bytes;
			continue;
		}
		left = wait_event_interruptible_timeout(jp_wait, jp_ready(), left);
		if (left < 0)
			return copied ? copied : left;
		if (!left)
			break;
	}
	return copied;
}

static long jp_ioctl(struct file *file, unsigned int cmd, unsigned long arg)
{
	struct pl_jetpipe_info info;

	if (cmd == PL_JETPIPE_WAIT)
		return wait_event_interruptible(jp_wait, jp_ready());
	if (cmd != PL_JETPIPE_INFO)
		return -ENOTTY;
	memset(&info, 0, sizeof(info));
	mutex_lock(&jp_lock);
	info.gen = jp_seen = jp_gen;
	info.open = jp_ss != NULL;
	if (jp_ss && jp_configured) {
		info.rate = jp_ss->runtime->rate;
		info.format = (__force __u32)jp_ss->runtime->format;
		info.channels = jp_ss->runtime->channels;
		info.buffer_frames = jp_ss->runtime->buffer_size;
		info.avail_frames = jp_avail();
	}
	mutex_unlock(&jp_lock);
	return copy_to_user((void __user *)arg, &info, sizeof(info)) ? -EFAULT : 0;
}

static int jp_dev_open(struct inode *inode, struct file *file)
{
	if (atomic_inc_return(&jp_users) != 1) {
		atomic_dec(&jp_users);
		return -EBUSY;
	}
	mutex_lock(&jp_lock);
	jp_seen = jp_gen - 1;
	mutex_unlock(&jp_lock);
	reader = 1;
	return nonseekable_open(inode, file);
}

static int jp_dev_release(struct inode *inode, struct file *file)
{
	reader = 0;
	atomic_dec(&jp_users);
	return 0;
}

static const struct file_operations jp_fops = {
	.owner = THIS_MODULE,
	.open = jp_dev_open,
	.release = jp_dev_release,
	.read = jp_read,
	.unlocked_ioctl = jp_ioctl,
	.llseek = no_llseek,
};

static struct miscdevice jp_misc = {
	.minor = MISC_DYNAMIC_MINOR,
	.name = "pl_jetpipe",
	.fops = &jp_fops,
};

static int __init jp_init(void)
{
	struct snd_pcm *pcm;
	int err;

	err = snd_card_create(index, "JetPipe", THIS_MODULE, 0, &jp_card);
	if (err < 0)
		return err;
	err = snd_pcm_new(jp_card, "JetPipe", 0, 1, 0, &pcm);
	if (err < 0)
		goto fail;
	snd_pcm_set_ops(pcm, SNDRV_PCM_STREAM_PLAYBACK, &jp_ops);
	strcpy(pcm->name, "JetPipe");
	strcpy(jp_card->driver, "JetPipe");
	strcpy(jp_card->shortname, "JetPipe");
	strcpy(jp_card->longname, "JetPipe USB DAC input");
	err = misc_register(&jp_misc);
	if (err < 0)
		goto fail;
	err = snd_card_register(jp_card);
	if (err < 0) {
		misc_deregister(&jp_misc);
		goto fail;
	}
	return 0;
fail:
	snd_card_free(jp_card);
	return err;
}

static void __exit jp_exit(void)
{
	misc_deregister(&jp_misc);
	snd_card_free(jp_card);
}

module_init(jp_init);
module_exit(jp_exit);
MODULE_DESCRIPTION("USB PCM hand-off to a user-space reader");
MODULE_LICENSE("GPL");
