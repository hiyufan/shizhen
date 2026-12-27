// 视频预览共用解析时签好的地址。封面和视频分别选路，换线路不改变原图下载和截图来源。
import { videoSources } from './api.js';
import { el } from './dom.js';

const COVER_TIMEOUT = 5000;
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
async function loadCover(src, request) {
  const timer = setTimeout(() => request.abort(), COVER_TIMEOUT);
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

async function showCover(video, preview) {
  for (const src of preview.covers) {
    const request = new AbortController();
    preview.request = request;
    const poster = await loadCover(src, request);
    preview.request = null;
    if (!previews.has(video)) {
      if (poster) URL.revokeObjectURL(poster);
      return;
    }
    if (poster) {
      video.poster = poster;
      return;
    }
  }
  // 没有可用封面时保持 poster 缺省，让浏览器直接显示首帧，不自动播放或另开播放器。
  if (video.preload === 'none') video.preload = 'metadata';
}

export function mediaVideo(url, coverUrl, attrs) {
  const [first, ...rest] = videoSources(url);
  const video = el('video', { ...attrs, src: first });
  video.addEventListener('error', () => {
    if (rest.length) video.src = rest.shift();
  });
  const preview = { covers: coverUrl ? videoSources(coverUrl) : [], request: null };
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
