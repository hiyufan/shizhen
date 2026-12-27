// 视频预览共用解析时签好的地址。封面和视频分别选路，换线路不改变原图下载和截图来源。
import { videoSources } from './api.js';
import { el } from './dom.js';
import { IOS } from './save.js';

// 前面的线路 5 秒没下完就换下一条；最后一条没得换，多等一会儿，网慢时封面晚到也能用上
const COVER_TIMEOUT = 5000;
const LAST_COVER_TIMEOUT = 15000;
// 封面 5 秒还没到就先显示首帧
const FRAME_DELAY = 5000;
const FIRST_FRAME = 0.001;
const previews = new Map();

// 多视频列表只在接近可视区时取封面。无封面时也只预载附近视频的首帧。
const nearby = new IntersectionObserver((entries) => {
  for (const { target, isIntersecting } of entries) {
    if (!isIntersecting) continue;
    nearby.unobserve(target);
    if (previews.has(target)) showCover(target, previews.get(target));
  }
}, { rootMargin: '240px' });

export function clearVideoPreviews() {
  nearby.disconnect();
  for (const [video, preview] of previews) {
    preview.request?.abort();
    if (video.poster) URL.revokeObjectURL(video.poster);
  }
  previews.clear();
}

// poster 加载失败不会触发 video 的 error。先确认图片能解码，再把同一份内容交给播放器，避免重复请求。
async function loadCover(src, request, timeout) {
  const timer = setTimeout(() => request.abort(), timeout);
  let url;
  try {
    const response = await fetch(src, { signal: request.signal });
    if (!response.ok) return null;
    url = URL.createObjectURL(await response.blob());
    await el('img', { src: url }).decode();
    return url;
  } catch {
    if (url) URL.revokeObjectURL(url);
    return null;
  } finally {
    clearTimeout(timer);
  }
}

// 不自动播放或另开播放器。电脑和安卓预载后自己会画首帧；iPhone 播放前是空白，要跳一下才画。
function showFirstFrame(video, preview) {
  if (!previews.has(video) || preview.frame) return;
  preview.frame = true;
  if (video.preload === 'none') video.preload = 'metadata';
  if (!IOS) return;
  const seek = () => {
    if (video.paused && !video.currentTime && !video.poster) video.currentTime = FIRST_FRAME;
  };
  if (video.readyState >= 1) seek();
  video.addEventListener('loadedmetadata', seek); // 换线路重新加载后还要再跳一次
}

function setPoster(video, poster) {
  video.poster = poster;
  // 跳转过的播放器不再显示 poster，重新加载才会；用户自己拖动过就不打扰
  if (video.paused && video.currentTime === FIRST_FRAME) video.load();
}

async function showCover(video, preview) {
  const timer = setTimeout(() => showFirstFrame(video, preview), FRAME_DELAY);
  const last = preview.covers.length - 1;
  try {
    for (const [index, src] of preview.covers.entries()) {
      const request = new AbortController();
      preview.request = request;
      const poster = await loadCover(src, request, index === last ? LAST_COVER_TIMEOUT : COVER_TIMEOUT);
      preview.request = null;
      if (!previews.has(video)) {
        if (poster) URL.revokeObjectURL(poster);
        return;
      }
      if (poster) {
        setPoster(video, poster);
        return;
      }
    }
    showFirstFrame(video, preview);
  } finally {
    clearTimeout(timer);
  }
}

export function mediaVideo(url, coverUrl, attrs) {
  const [first, ...rest] = videoSources(url);
  const video = el('video', { ...attrs, src: first });
  video.addEventListener('error', () => {
    if (rest.length) video.src = rest.shift();
  });
  const preview = { covers: coverUrl ? videoSources(coverUrl) : [], request: null, frame: false };
  previews.set(video, preview);
  video.addEventListener('play', () => {
    nearby.unobserve(video);
    preview.request?.abort();
    if (!video.poster) previews.delete(video);
  }, { once: true });
  if (video.preload === 'none') nearby.observe(video);
  else showCover(video, preview);
  return video;
}
