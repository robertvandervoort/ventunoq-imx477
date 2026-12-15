/*
 * vq-camera: raw camera frames to colour JPEGs on the Arduino VENTUNO Q. No vendor
 * camera stack.
 *
 * Takes raw Bayer frames from the kernel's V4L2 capture node (qcom-camss, sensor driver
 * imx477 or imx708), controls the sensor's exposure and gain itself, and turns each frame into a
 * colour JPEG of the sensor's full size.
 *
 *   unpack (MIPI CSI-2 packed 10/12 bit) -> black level -> white balance ->
 *   demosaic (Malvar-He-Cutler) -> colour matrix -> sRGB curve -> JPEG
 *
 * Live:  vq-camera --device /dev/videoN --sensor /dev/v4l-subdevM [options]
 *        writes a multipart JPEG stream to stdout ("--vqframe" parts), log to stderr.
 *        Each part has a header "X-Monotonic-Us": the kernel's timestamp of that frame,
 *        microseconds on this board's monotonic clock (taken when the frame has arrived).
 * File:  vq-camera --file IN.raw --width W --height H --stride S --bits B
 *                       [--frame N] --out OUT.jpg [options]
 *
 * Options:
 *   --order rggb|grbg|gbrg|bggr  Bayer order (live: taken from the capture format)
 *   --wb R,B | --wb auto         white balance gains for red and blue (default auto)
 *   --ccm a,b,c,d,e,f,g,h,i      colour matrix, row by row (default identity)
 *   --gain G                     extra gain after the sensor (default 1.0)
 *   --black N                    black level at the sensor's bit depth (default 64/256)
 *   --quality Q                  JPEG quality (default 90)
 *   --fps F                      live: most pictures per second to produce (default 5)
 *   --frames N                   live: stop after N pictures (default: run until a signal)
 *   --target T                   live: exposure target, mean green as a share of white
 *                                (default 0.15)
 *   --state FILE                 live: remember exposure and gain here between runs
 *   --follow /dev/v4l-subdevK    live: no exposure control of its own; copy the exposure
 *                                (in lines) and the gain of that other sensor, so two
 *                                cameras in hardware sync expose for the same time
 *
 * Build: gcc -O3 -fopenmp -o vq-camera vq-camera.c -ljpeg -lm
 * Docs: ../docs/REFERENCE.md.
 */
#include <errno.h>
#include <fcntl.h>
#include <getopt.h>
#include <math.h>
#include <poll.h>
#include <signal.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/ioctl.h>
#include <sys/mman.h>
#include <time.h>
#include <unistd.h>
#include <jpeglib.h>
#include <linux/videodev2.h>

#define PAD 2
#define NBUF 4

struct isp {
	int w, h, stride, bits, red_x, red_y, black, quality;
	int wb_auto;
	float wb_r, wb_b, gain, ccm[9];
	float *raw;		/* padded plane, (w + 2 PAD) x (h + 2 PAD) */
	uint8_t *rgb;
	uint8_t lut[4097];
};

struct stats {
	double mean[3];		/* R, G, B after black level, sensor units */
	double clipped;		/* share of sampled pixels at the white level */
	int white;
};

static volatile sig_atomic_t stop_flag;
static void on_signal(int sig) { (void)sig; stop_flag = 1; }

static double now_s(void)
{
	struct timespec ts;
	clock_gettime(CLOCK_MONOTONIC, &ts);
	return ts.tv_sec + ts.tv_nsec / 1e9;
}

static void die(const char *msg)
{
	fprintf(stderr, "vq-camera: %s\n", msg);
	exit(1);
}

static inline int reflect(int v, int n)
{
	if (v < 0)
		return -v;
	if (v >= n)
		return 2 * (n - 1) - v;
	return v;
}

static inline int px12(const uint8_t *row, int x)
{
	const uint8_t *s = row + (x >> 1) * 3;
	return (x & 1) ? (s[1] << 4) | (s[2] >> 4) : (s[0] << 4) | (s[2] & 0x0f);
}

static inline int px10(const uint8_t *row, int x)
{
	const uint8_t *s = row + (x >> 2) * 5;
	int k = x & 3;
	return (s[k] << 2) | ((s[4] >> (2 * k)) & 3);
}

static void isp_init(struct isp *p)
{
	if (p->w < 4 || p->h < 2 || p->w % 4 || p->h % 2)
		die("width must be a multiple of 4 and height even");
	if (p->bits != 10 && p->bits != 12)
		die("bit depth must be 10 or 12");
	if (p->stride < (p->bits == 12 ? p->w * 3 / 2 : p->w * 5 / 4))
		die("stride is too small for the width");
	if (p->black < 0)
		p->black = p->bits == 12 ? 256 : 64;
	p->raw = malloc(sizeof(float) * (size_t)(p->w + 2 * PAD) * (p->h + 2 * PAD));
	p->rgb = malloc((size_t)p->w * p->h * 3);
	if (!p->raw || !p->rgb)
		die("out of memory");
	for (int i = 0; i <= 4096; i++) {
		double v = i / 4096.0;
		v = v <= 0.0031308 ? 12.92 * v : 1.055 * pow(v, 1 / 2.4) - 0.055;
		p->lut[i] = (uint8_t)(v * 255.0 + 0.5);
	}
}

/* Channel means and clipping on a sparse grid, straight from the packed frame. */
static void isp_stats(const struct isp *p, const uint8_t *packed, struct stats *st)
{
	double sum[3] = { 0, 0, 0 };
	long cnt[3] = { 0, 0, 0 }, clipped = 0, sampled = 0;
	const int white = (1 << p->bits) - 1 - p->black;

	for (int y = 0; y + 1 < p->h; y += 16) {
		for (int dy = 0; dy < 2; dy++) {
			const uint8_t *row = packed + (size_t)(y + dy) * p->stride;
			for (int x = 0; x + 1 < p->w; x += 16) {
				for (int dx = 0; dx < 2; dx++) {
					int v = (p->bits == 12 ? px12(row, x + dx) : px10(row, x + dx)) - p->black;
					int isr = (dx == p->red_x) && (dy == p->red_y);
					int isb = (dx != p->red_x) && (dy != p->red_y);
					int c = isr ? 0 : isb ? 2 : 1;
					sampled++;
					if (v >= white - 1) { clipped++; continue; }
					sum[c] += v > 0 ? v : 0;
					cnt[c]++;
				}
			}
		}
	}
	for (int c = 0; c < 3; c++)
		st->mean[c] = cnt[c] ? sum[c] / cnt[c] : 0;
	st->clipped = sampled ? (double)clipped / sampled : 0;
	st->white = white;
}

/* One packed frame to a JPEG in memory. The caller frees *jpeg. */
static void isp_process(struct isp *p, const uint8_t *packed, float wb_r, float wb_b,
			uint8_t **jpeg, unsigned long *jpeg_len)
{
	const int w = p->w, h = p->h, pw = w + 2 * PAD, ph = h + 2 * PAD;
	const int black = p->black, white = (1 << p->bits) - 1 - black;
	const int red_x = p->red_x, red_y = p->red_y;
	const float scale = p->gain / white;
	float *raw = p->raw;
	const float *ccm = p->ccm;
	const uint8_t *lut = p->lut;

	/* Unpack, remove the black level, white balance, scale to 0..1. Clipped stays white. */
	#pragma omp parallel for
	for (int y = 0; y < h; y++) {
		const uint8_t *s = packed + (size_t)y * p->stride;
		float *d = raw + (size_t)(y + PAD) * pw + PAD;
		const int red_row = (y & 1) == red_y;
		const float g_even = (red_row ? (red_x == 0 ? wb_r : 1.0f) : (red_x == 0 ? 1.0f : wb_b)) * scale;
		const float g_odd = (red_row ? (red_x == 1 ? wb_r : 1.0f) : (red_x == 1 ? 1.0f : wb_b)) * scale;
		if (p->bits == 12) {
			for (int x = 0; x < w; x += 2, s += 3) {
				int p0 = ((s[0] << 4) | (s[2] & 0x0f)) - black;
				int p1 = ((s[1] << 4) | (s[2] >> 4)) - black;
				float v0 = (p0 > 0 ? p0 : 0) * g_even, v1 = (p1 > 0 ? p1 : 0) * g_odd;
				d[x] = v0 > 1.0f ? 1.0f : v0;
				d[x + 1] = v1 > 1.0f ? 1.0f : v1;
			}
		} else {
			for (int x = 0; x < w; x += 4, s += 5) {
				for (int k = 0; k < 4; k++) {
					int q = ((s[k] << 2) | ((s[4] >> (2 * k)) & 3)) - black;
					float v = (q > 0 ? q : 0) * ((k & 1) ? g_odd : g_even);
					d[x + k] = v > 1.0f ? 1.0f : v;
				}
			}
		}
	}
	/* Border by reflection, keeping the Bayer parity. */
	for (int y = 0; y < ph; y++) {
		int sy = reflect(y - PAD, h) + PAD;
		float *row = raw + (size_t)y * pw;
		if (sy != y)
			memcpy(row + PAD, raw + (size_t)sy * pw + PAD, sizeof(float) * (size_t)w);
		for (int x = 0; x < PAD; x++) {
			row[x] = row[reflect(x - PAD, w) + PAD];
			row[w + PAD + x] = row[reflect(w + x, w) + PAD];
		}
	}

	#pragma omp parallel for
	for (int y = 0; y < h; y++) {
		const float *q = raw + (size_t)(y + PAD) * pw + PAD;
		uint8_t *o = p->rgb + (size_t)y * w * 3;
		const int red_row = (y & 1) == red_y;
		for (int x = 0; x < w; x++, q++) {
			const float c = q[0];
			const float n = q[-pw], s = q[pw], e = q[1], wv = q[-1];
			const float nn = q[-2 * pw], ss = q[2 * pw], ee = q[2], ww = q[-2];
			const float diag = q[-pw - 1] + q[-pw + 1] + q[pw - 1] + q[pw + 1];
			const int red_col = (x & 1) == red_x;
			float r, g, b;
			if (red_row == red_col) {	/* red or blue site */
				float other = (2 * diag + 6 * c - 1.5f * (nn + ss + ee + ww)) * 0.125f;
				g = (2 * (n + s + e + wv) + 4 * c - (nn + ss + ee + ww)) * 0.125f;
				if (red_row) { r = c; b = other; } else { b = c; r = other; }
			} else {			/* green site */
				float horiz = (4 * (e + wv) + 5 * c - diag - (ee + ww) + 0.5f * (nn + ss)) * 0.125f;
				float vert = (4 * (n + s) + 5 * c - diag - (nn + ss) + 0.5f * (ee + ww)) * 0.125f;
				g = c;
				if (red_row) { r = horiz; b = vert; } else { r = vert; b = horiz; }
			}
			float R = ccm[0] * r + ccm[1] * g + ccm[2] * b;
			float G = ccm[3] * r + ccm[4] * g + ccm[5] * b;
			float B = ccm[6] * r + ccm[7] * g + ccm[8] * b;
			R = R < 0 ? 0 : R > 1 ? 1 : R;
			G = G < 0 ? 0 : G > 1 ? 1 : G;
			B = B < 0 ? 0 : B > 1 ? 1 : B;
			o[3 * x] = lut[(int)(R * 4096.0f)];
			o[3 * x + 1] = lut[(int)(G * 4096.0f)];
			o[3 * x + 2] = lut[(int)(B * 4096.0f)];
		}
	}

	struct jpeg_compress_struct cinfo;
	struct jpeg_error_mgr jerr;
	*jpeg = NULL;
	*jpeg_len = 0;
	cinfo.err = jpeg_std_error(&jerr);
	jpeg_create_compress(&cinfo);
	jpeg_mem_dest(&cinfo, jpeg, jpeg_len);
	cinfo.image_width = w;
	cinfo.image_height = h;
	cinfo.input_components = 3;
	cinfo.in_color_space = JCS_RGB;
	jpeg_set_defaults(&cinfo);
	jpeg_set_quality(&cinfo, p->quality, TRUE);
	jpeg_start_compress(&cinfo, TRUE);
	while (cinfo.next_scanline < cinfo.image_height) {
		JSAMPROW row = p->rgb + (size_t)cinfo.next_scanline * w * 3;
		jpeg_write_scanlines(&cinfo, &row, 1);
	}
	jpeg_finish_compress(&cinfo);
	jpeg_destroy_compress(&cinfo);
}

static void wb_from_stats(const struct isp *p, const struct stats *st, float *r, float *b)
{
	if (!p->wb_auto) { *r = p->wb_r; *b = p->wb_b; return; }
	/* Grey world. */
	*r = st->mean[0] > 1 ? st->mean[1] / st->mean[0] : 1;
	*b = st->mean[2] > 1 ? st->mean[1] / st->mean[2] : 1;
}

/* ---- sensor controls ---- */

static int ctrl_range(int fd, uint32_t id, int *min, int *max)
{
	struct v4l2_queryctrl q = { .id = id };
	if (ioctl(fd, VIDIOC_QUERYCTRL, &q) < 0)
		return -1;
	*min = q.minimum; *max = q.maximum;
	return 0;
}

static int ctrl_get(int fd, uint32_t id, int *value)
{
	struct v4l2_control c = { .id = id };
	if (ioctl(fd, VIDIOC_G_CTRL, &c) < 0)
		return -1;
	*value = c.value;
	return 0;
}

static int ctrl_set(int fd, uint32_t id, int value)
{
	struct v4l2_ext_control c = { .id = id, .value = value };
	struct v4l2_ext_controls cs = { .which = V4L2_CTRL_WHICH_CUR_VAL, .count = 1, .controls = &c };
	return ioctl(fd, VIDIOC_S_EXT_CTRLS, &cs);
}

struct ae {
	int fd, exp_min, exp_max, gain_min, gain_max;
	double total;		/* exposure lines x analogue gain multiplier */
	double target;
	int exposure, gain_code;
};

/* IMX477 analogue gain: multiplier = 1024 / (1024 - code). */
static void ae_apply(struct ae *a)
{
	double t = a->total;
	if (t < a->exp_min) t = a->exp_min;
	double exposure = t > a->exp_max ? a->exp_max : t;
	double mult = t / exposure;
	int code = (int)(1024.0 - 1024.0 / mult + 0.5);
	if (code < a->gain_min) code = a->gain_min;
	if (code > a->gain_max) code = a->gain_max;
	a->exposure = (int)(exposure + 0.5);
	a->gain_code = code;
	a->total = a->exposure * (1024.0 / (1024.0 - code));
	if (ctrl_set(a->fd, V4L2_CID_EXPOSURE, a->exposure) < 0 ||
	    ctrl_set(a->fd, V4L2_CID_ANALOGUE_GAIN, a->gain_code) < 0)
		fprintf(stderr, "vq-camera: setting exposure or gain failed: %s\n", strerror(errno));
}

/* Copy the leader sensor's exposure and gain, held to this sensor's own limits. */
static void ae_follow(struct ae *a, int leader_fd)
{
	int exposure, code;
	if (ctrl_get(leader_fd, V4L2_CID_EXPOSURE, &exposure) < 0 ||
	    ctrl_get(leader_fd, V4L2_CID_ANALOGUE_GAIN, &code) < 0)
		return;
	if (exposure > a->exp_max) exposure = a->exp_max;
	if (exposure < a->exp_min) exposure = a->exp_min;
	if (code > a->gain_max) code = a->gain_max;
	if (code < a->gain_min) code = a->gain_min;
	if (exposure == a->exposure && code == a->gain_code)
		return;
	a->exposure = exposure;
	a->gain_code = code;
	a->total = exposure * (1024.0 / (1024.0 - code));
	if (ctrl_set(a->fd, V4L2_CID_EXPOSURE, exposure) < 0 ||
	    ctrl_set(a->fd, V4L2_CID_ANALOGUE_GAIN, code) < 0)
		fprintf(stderr, "vq-camera: setting exposure or gain failed: %s\n", strerror(errno));
}

/* Returns how far off the frame was: 1.0 means on target. */
static double ae_update(struct ae *a, const struct stats *st)
{
	double level = st->mean[1] / st->white;
	double target = a->target;
	if (st->clipped > 0.03)
		target *= 0.8;
	if (level < 0.002) level = 0.002;
	double ratio = target / level;
	if (ratio > 4) ratio = 4;
	if (ratio < 0.25) ratio = 0.25;
	if (ratio > 0.92 && ratio < 1.08)
		return ratio;
	double before = a->total;
	a->total *= pow(ratio, 0.8);
	ae_apply(a);
	if (fabs(a->total - before) < 0.01 * before)
		return 1.0;	/* at the end of the sensor's range: this is as close as it gets */
	return ratio;
}

/* ---- live capture ---- */

static int order_from_fourcc(uint32_t f, int *bits, int *red_x, int *red_y)
{
	switch (f) {
	case V4L2_PIX_FMT_SRGGB12P: *bits = 12; *red_x = 0; *red_y = 0; return 0;
	case V4L2_PIX_FMT_SGRBG12P: *bits = 12; *red_x = 1; *red_y = 0; return 0;
	case V4L2_PIX_FMT_SGBRG12P: *bits = 12; *red_x = 0; *red_y = 1; return 0;
	case V4L2_PIX_FMT_SBGGR12P: *bits = 12; *red_x = 1; *red_y = 1; return 0;
	case V4L2_PIX_FMT_SRGGB10P: *bits = 10; *red_x = 0; *red_y = 0; return 0;
	case V4L2_PIX_FMT_SGRBG10P: *bits = 10; *red_x = 1; *red_y = 0; return 0;
	case V4L2_PIX_FMT_SGBRG10P: *bits = 10; *red_x = 0; *red_y = 1; return 0;
	case V4L2_PIX_FMT_SBGGR10P: *bits = 10; *red_x = 1; *red_y = 1; return 0;
	}
	return -1;
}

static void requeue(int fd, int index)
{
	struct v4l2_plane pl = { 0 };
	struct v4l2_buffer b = { .type = V4L2_BUF_TYPE_VIDEO_CAPTURE_MPLANE, .memory = V4L2_MEMORY_MMAP,
				 .index = index, .length = 1, .m.planes = &pl };
	ioctl(fd, VIDIOC_QBUF, &b);
}

static int run_live(struct isp *p, const char *device, const char *sensor, double fps,
		    long frames, double target, const char *state_path, int order_given,
		    const char *follow)
{
	const enum v4l2_buf_type type = V4L2_BUF_TYPE_VIDEO_CAPTURE_MPLANE;
	int fd = open(device, O_RDWR | O_NONBLOCK);
	if (fd < 0) { perror(device); return 1; }
	struct v4l2_format fmt = { .type = type };
	if (ioctl(fd, VIDIOC_G_FMT, &fmt) < 0) { perror("VIDIOC_G_FMT"); return 1; }
	int bits, rx, ry;
	if (order_from_fourcc(fmt.fmt.pix_mp.pixelformat, &bits, &rx, &ry) < 0)
		die("the capture node is not set to a packed 10 or 12 bit Bayer format");
	p->w = fmt.fmt.pix_mp.width;
	p->h = fmt.fmt.pix_mp.height;
	p->stride = fmt.fmt.pix_mp.plane_fmt[0].bytesperline;
	p->bits = bits;
	if (!order_given) { p->red_x = rx; p->red_y = ry; }
	isp_init(p);

	struct ae ae = { .fd = -1, .target = target };
	int leader_fd = -1;
	if (follow && !sensor)
		die("--follow needs --sensor");
	if (sensor) {
		ae.fd = open(sensor, O_RDWR);
		if (ae.fd < 0) { perror(sensor); return 1; }
		if (ctrl_range(ae.fd, V4L2_CID_EXPOSURE, &ae.exp_min, &ae.exp_max) < 0 ||
		    ctrl_range(ae.fd, V4L2_CID_ANALOGUE_GAIN, &ae.gain_min, &ae.gain_max) < 0)
			die("the sensor has no exposure or gain control");
		if (ae.gain_max > 960) ae.gain_max = 960;	/* x16 */
		ae.total = ae.exp_max / 4.0;
		if (follow) {
			leader_fd = open(follow, O_RDWR);
			if (leader_fd < 0) { perror(follow); return 1; }
			state_path = NULL;
		}
		if (state_path) {
			FILE *f = fopen(state_path, "r");
			double t;
			if (f) { if (fscanf(f, "%lf", &t) == 1 && t >= ae.exp_min) ae.total = t; fclose(f); }
		}
		if (leader_fd >= 0) {
			ae.exposure = ae.gain_code = -1;
			ae_follow(&ae, leader_fd);
		} else {
			ae_apply(&ae);
		}
	}

	struct v4l2_requestbuffers req = { .count = NBUF, .type = type, .memory = V4L2_MEMORY_MMAP };
	if (ioctl(fd, VIDIOC_REQBUFS, &req) < 0) { perror("VIDIOC_REQBUFS"); return 1; }
	if (req.count > NBUF) req.count = NBUF;
	void *maps[NBUF]; size_t lens[NBUF];
	for (unsigned i = 0; i < req.count; i++) {
		struct v4l2_plane pl = { 0 };
		struct v4l2_buffer b = { .type = type, .memory = V4L2_MEMORY_MMAP, .index = i, .length = 1, .m.planes = &pl };
		if (ioctl(fd, VIDIOC_QUERYBUF, &b) < 0) { perror("VIDIOC_QUERYBUF"); return 1; }
		lens[i] = pl.length;
		maps[i] = mmap(NULL, pl.length, PROT_READ, MAP_SHARED, fd, pl.m.mem_offset);
		if (maps[i] == MAP_FAILED) { perror("mmap"); return 1; }
		if (ioctl(fd, VIDIOC_QBUF, &b) < 0) { perror("VIDIOC_QBUF"); return 1; }
	}
	int t = type;
	if (ioctl(fd, VIDIOC_STREAMON, &t) < 0) { perror("VIDIOC_STREAMON"); return 1; }
	fprintf(stderr, "vq-camera: streaming %dx%d %d bit stride %d from %s; exposure %d..%d lines%s%s\n",
		p->w, p->h, p->bits, p->stride, device, ae.exp_min, ae.exp_max,
		follow ? "; exposure and gain copied from " : "", follow ? follow : "");

	long captured = 0, emitted = 0;
	double last_emit = 0, last_frame = now_s(), t_start = now_s();
	int since_ae = 0, settled = sensor ? 0 : 1, rc = 0;
	long long have_us = 0;
	while (!stop_flag && (frames <= 0 || emitted < frames)) {
		struct pollfd pfd = { .fd = fd, .events = POLLIN };
		int pr = poll(&pfd, 1, 500);
		if (pr < 0 && errno != EINTR) { perror("poll"); rc = 2; break; }
		if (pr <= 0) {
			if (now_s() - last_frame > 5.0) { fprintf(stderr, "vq-camera: no frame for 5 s\n"); rc = 2; break; }
			continue;
		}
		/* Take every finished buffer; keep only the newest. */
		int have = -1;
		for (;;) {
			struct v4l2_plane pl = { 0 };
			struct v4l2_buffer b = { .type = type, .memory = V4L2_MEMORY_MMAP, .length = 1, .m.planes = &pl };
			if (ioctl(fd, VIDIOC_DQBUF, &b) < 0)
				break;
			captured++;
			if (have >= 0)
				requeue(fd, have);
			have = b.index;
			have_us = (long long)b.timestamp.tv_sec * 1000000LL + b.timestamp.tv_usec;
		}
		if (have < 0)
			continue;
		last_frame = now_s();
		const uint8_t *packed = maps[have];
		struct stats st;
		isp_stats(p, packed, &st);
		if (leader_fd >= 0) {
			/* A sync sink's first frame is exposed while it waits for the first pulse
			 * and comes out white (seen 2026-12-14); leave the first few out. */
			ae_follow(&ae, leader_fd);
			if (captured > 4)
				settled = 1;
		} else if (ae.fd >= 0 && ++since_ae >= 3) {	/* a change shows two frames later */
			double ratio = ae_update(&ae, &st);
			since_ae = 0;
			if (!settled && ((ratio > 0.85 && ratio < 1.18) || captured > 40))
				settled = 1;
		}
		double now = now_s();
		if (settled && now - last_emit >= 1.0 / fps) {
			float wr, wb;
			uint8_t *jpeg; unsigned long len;
			wb_from_stats(p, &st, &wr, &wb);
			isp_process(p, packed, wr, wb, &jpeg, &len);
			printf("--vqframe\r\nContent-Type: image/jpeg\r\nX-Monotonic-Us: %lld\r\nContent-Length: %lu\r\n\r\n",
			       have_us, len);
			fwrite(jpeg, 1, len, stdout);
			fputs("\r\n", stdout);
			int gone = fflush(stdout) != 0;	/* the reader went away */
			free(jpeg);
			if (emitted == 0)
				fprintf(stderr, "vq-camera: first picture %.2f s after start; exposure %d lines, gain code %d, level %.3f\n",
					now_s() - t_start, ae.exposure, ae.gain_code, st.mean[1] / st.white);
			emitted++;
			last_emit = now;
			if (gone) { requeue(fd, have); break; }
		}
		requeue(fd, have);
	}
	ioctl(fd, VIDIOC_STREAMOFF, &t);
	for (unsigned i = 0; i < req.count; i++)
		munmap(maps[i], lens[i]);
	if (ae.fd >= 0 && state_path) {
		FILE *f = fopen(state_path, "w");
		if (f) { fprintf(f, "%.1f\n", ae.total); fclose(f); }
	}
	fprintf(stderr, "vq-camera: stopped; %ld frames captured, %ld pictures in %.1f s; exposure %d lines, gain code %d\n",
		captured, emitted, now_s() - t_start, ae.exposure, ae.gain_code);
	close(fd);
	return rc;
}

static int run_file(struct isp *p, const char *in, long frame, const char *out)
{
	isp_init(p);
	size_t bytes = (size_t)p->stride * p->h;
	uint8_t *packed = malloc(bytes);
	FILE *f = fopen(in, "rb");
	if (!f || !packed) die("cannot open the input file");
	if (fseek(f, (long)(bytes * frame), SEEK_SET) || fread(packed, 1, bytes, f) != bytes)
		die("the input has no such frame");
	fclose(f);
	struct stats st;
	float wr, wb;
	uint8_t *jpeg; unsigned long len;
	double t0 = now_s();
	isp_stats(p, packed, &st);
	wb_from_stats(p, &st, &wr, &wb);
	isp_process(p, packed, wr, wb, &jpeg, &len);
	double t1 = now_s();
	FILE *o = fopen(out, "wb");
	if (!o || fwrite(jpeg, 1, len, o) != len) die("cannot write the output file");
	fclose(o);
	printf("%dx%d %d bit; means R %.1f G %.1f B %.1f of %d; clipped %.2f%%; white balance R %.3f B %.3f; %.3f s\n",
	       p->w, p->h, p->bits, st.mean[0], st.mean[1], st.mean[2], st.white, 100 * st.clipped, wr, wb, t1 - t0);
	return 0;
}

int main(int argc, char **argv)
{
	struct isp p = { .black = -1, .quality = 90, .wb_auto = 1, .wb_r = 1, .wb_b = 1, .gain = 1,
			 .ccm = { 1, 0, 0, 0, 1, 0, 0, 0, 1 } };
	const char *device = NULL, *sensor = NULL, *file = NULL, *out = NULL, *state = NULL, *follow = NULL;
	double fps = 5, target = 0.15;
	long frames = 0, frame = 0;
	int order_given = 0, c;
	static const struct option opts[] = {
		{ "device", 1, 0, 'd' }, { "sensor", 1, 0, 's' }, { "file", 1, 0, 'f' }, { "out", 1, 0, 'o' },
		{ "width", 1, 0, 'W' }, { "height", 1, 0, 'H' }, { "stride", 1, 0, 'S' }, { "bits", 1, 0, 'B' },
		{ "frame", 1, 0, 'n' }, { "order", 1, 0, 'O' }, { "wb", 1, 0, 'w' }, { "ccm", 1, 0, 'c' },
		{ "gain", 1, 0, 'g' }, { "black", 1, 0, 'b' }, { "quality", 1, 0, 'q' }, { "fps", 1, 0, 'r' },
		{ "frames", 1, 0, 'N' }, { "target", 1, 0, 't' }, { "state", 1, 0, 'T' }, { "follow", 1, 0, 'F' },
		{ 0, 0, 0, 0 }
	};
	while ((c = getopt_long(argc, argv, "", opts, NULL)) != -1) {
		switch (c) {
		case 'd': device = optarg; break;
		case 's': sensor = optarg; break;
		case 'f': file = optarg; break;
		case 'o': out = optarg; break;
		case 'W': p.w = atoi(optarg); break;
		case 'H': p.h = atoi(optarg); break;
		case 'S': p.stride = atoi(optarg); break;
		case 'B': p.bits = atoi(optarg); break;
		case 'n': frame = atol(optarg); break;
		case 'O':
			if (!strcmp(optarg, "rggb")) { p.red_x = 0; p.red_y = 0; }
			else if (!strcmp(optarg, "grbg")) { p.red_x = 1; p.red_y = 0; }
			else if (!strcmp(optarg, "gbrg")) { p.red_x = 0; p.red_y = 1; }
			else if (!strcmp(optarg, "bggr")) { p.red_x = 1; p.red_y = 1; }
			else die("bad --order");
			order_given = 1;
			break;
		case 'w':
			if (!strcmp(optarg, "auto")) p.wb_auto = 1;
			else if (sscanf(optarg, "%f,%f", &p.wb_r, &p.wb_b) == 2) p.wb_auto = 0;
			else die("bad --wb");
			break;
		case 'c':
			if (sscanf(optarg, "%f,%f,%f,%f,%f,%f,%f,%f,%f", &p.ccm[0], &p.ccm[1], &p.ccm[2], &p.ccm[3],
				   &p.ccm[4], &p.ccm[5], &p.ccm[6], &p.ccm[7], &p.ccm[8]) != 9)
				die("bad --ccm");
			break;
		case 'g': p.gain = atof(optarg); break;
		case 'b': p.black = atoi(optarg); break;
		case 'q': p.quality = atoi(optarg); break;
		case 'r': fps = atof(optarg); break;
		case 'N': frames = atol(optarg); break;
		case 't': target = atof(optarg); break;
		case 'T': state = optarg; break;
		case 'F': follow = optarg; break;
		default: die("unknown option; see the top of vq-camera.c");
		}
	}
	if (fps <= 0) fps = 5;
	struct sigaction sa = { .sa_handler = on_signal };
	sigaction(SIGINT, &sa, NULL);
	sigaction(SIGTERM, &sa, NULL);
	signal(SIGPIPE, SIG_IGN);
	if (device)
		return run_live(&p, device, sensor, fps, frames, target, state, order_given, follow);
	if (file && out)
		return run_file(&p, file, frame, out);
	die("give --device (live) or --file and --out");
	return 1;
}
