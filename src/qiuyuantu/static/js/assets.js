// 动态素材与壁纸：保留图片实际格式，动态图片按需进入现有转换器。
import { jobDownload, mediaDownload, mediaVideo, postJSON, proxy, proxyImg, sigOf, sourcesOf, trackDownload, watchJob } from './api.js';
import { openConverter } from './converter.js';
import { el } from './dom.js';
import { serverMessage, t } from './i18n.js';
import { imageButton, oneFile, PHOTOS, photosButton } from './save.js';

export function assetImages(data, title) {
  const tiles = data.images.filter(image => image.url).map((image, index) => {
    const name = title + '_' + (index + 1);
    const url = proxy(image.url, name, true);
    const save = imageButton(t('下载原图'), url, name, false);
    save.className = 'btn sm dark';
    const actions = [save];
    if (PHOTOS) actions.unshift(imageButton(t('存到相册'), url, name));
    if ((data.source === 'steam' && !data.video_url) || (data.source === 'miyoushe' && /\.gif(?:[?#]|$)/i.test(image.url))) {
      const request = { url: image.url, title: name, sig: sigOf(image.url), image: true };
      actions.push(el('button', { class: 'btn sm', type: 'button', onclick: () => openConverter(request, 'gif') }, t('转 GIF')));
      actions.push(el('button', { class: 'btn sm quiet', type: 'button', onclick: () => openConverter(request, 'livephoto') }, t('做成实况照片')));
    }
    return el('div', { class: 'card asset-tile' },
      proxyImg(image.url, { alt: title + ' ' + (index + 1), loading: 'lazy' }),
      el('div', { class: 'group' }, ...actions));
  });
  return el('div', { class: 'asset-gallery' }, ...tiles);
}

export function independentAssets(data, title) {
  const tiles = data.assets.filter(asset => asset.url).map((asset, index) => {
    const name = title + '_' + (index + 1);
    const isVideo = asset.kind === 'video';
    const preview = assetPreview(asset, title);
    const actions = assetDownloads(asset, name);
    if (isVideo || asset.kind === 'animation') {
      const request = assetRequest(asset, name);
      actions.push(el('button', { class: 'btn sm', type: 'button', onclick: () => openConverter(request, 'gif') }, t('转 GIF')));
      actions.push(el('button', { class: 'btn sm quiet', type: 'button', onclick: () => openConverter(request, 'livephoto') }, t('做成实况照片')));
    }
    // Telegram 的独立素材：贴纸包里是贴纸，频道帖子里是相册中的多个视频
    const label = ['telegram', 'twitter', 'eslite'].includes(data.source) ? t(isVideo ? '视频 {number}' : '贴纸 {number}', { number: index + 1 })
      : (asset.label || title).split(' · ').map(part => t(part)).join(' · ');
    return el('div', { class: 'card asset-tile asset-item' },
      el('h3', {}, label), preview, el('div', { class: 'group' }, ...actions));
  });
  return el('div', { class: 'asset-gallery' }, ...tiles);
}

function assetPreview(asset, title) {
  if (/\.m3u8(?:[?#]|$)/i.test(asset.url)) {
    return streamPreview(asset, title);
  }
  if (asset.kind === 'video') {
    return mediaVideo(asset.url, { controls: true, playsinline: true, preload: 'none', poster: asset.cover_url ? proxy(asset.cover_url) : null });
  }
  if (['json', 'svga', 'pag', 'vap', 'zip'].includes(asset.ext) && !asset.cover_url) {
    return el('div', { class: 'asset-placeholder' },
      el('strong', {}, asset.ext === 'json' ? 'LOTTIE' : asset.ext.toUpperCase()), el('p', {}, t('转换后预览动画')));
  }
  return proxyImg(asset.cover_url || asset.url, { alt: t(asset.label || title), loading: 'lazy' });
}

function streamPreview(asset, title) {
  return asset.cover_url ? proxyImg(asset.cover_url, { alt: asset.label || title, loading: 'lazy' })
    : el('div', { class: 'asset-placeholder' }, el('strong', {}, 'HLS'), el('p', {}, t('下载后播放视频')));
}

function assetDownloads(asset, name) {
  if (/\.m3u8(?:[?#]|$)/i.test(asset.url)) return [streamDownload(asset, name)];
  if (['tgs', 'json', 'zip', 'svga', 'pag', 'vap'].includes(asset.ext)) {
    const filename = name + '.' + asset.ext;
    return [el('a', {
      class: 'btn sm dark', href: mediaDownload(asset.url, filename), download: filename,
      onclick: () => trackDownload(asset.url),
    }, ['svga', 'pag', 'vap'].includes(asset.ext) ? t('下载原始文件') : t({ json: '下载原始 JSON', zip: '下载帧包 ZIP', tgs: '下载原始 TGS' }[asset.ext]))];
  }
  if (asset.kind !== 'video') {
    const url = proxy(asset.url, name, true);
    const save = imageButton(t('下载原图'), url, name, false);
    save.className = 'btn sm dark';
    return PHOTOS ? [imageButton(t('存到相册'), url, name), save] : [save];
  }
  const ext = /\.webm(?:[?#]|$)/i.test(asset.url) ? 'webm' : 'mp4';
  const filename = name + '.' + ext;
  const save = el('a', {
    class: 'btn sm dark', href: mediaDownload(asset.url, filename), download: filename,
    onclick: () => trackDownload(asset.url),
  }, t('下载视频'));
  return PHOTOS && ext === 'mp4'
    ? [photosButton(t('存到相册'), oneFile(() => sourcesOf(asset.url), name, 'video/mp4')), save]
    : [save];
}

function assetRequest(asset, title) {
  const key = /\.m3u8(?:[?#]|$)/i.test(asset.url) ? 'page_url' : 'url';
  const format = key === 'page_url' ? { format_spec: 'bv*+ba/b/bv' } : {};
  return { [key]: asset.url, title, sig: sigOf(asset.url), image: asset.kind !== 'video', ...format };
}

function streamDownload(asset, title) {
  const button = el('button', { class: 'btn sm dark', type: 'button' }, t('下载视频'));
  button.addEventListener('click', async () => {
    if (button.disabled) return;
    button.disabled = true;
    try {
      const job = await postJSON('/api/download', { page_url: asset.url, format_spec: 'bv*+ba/b/bv', sig: sigOf(asset.url), title });
      const done = await watchJob(job, state => { button.textContent = serverMessage(state.message, '下载中 '); });
      button.replaceWith(el('a', { class: 'btn sm dark', ...jobDownload(done) }, t('下载视频')));
    } catch (error) {
      button.textContent = error.message;
      button.disabled = false;
    }
  });
  return button;
}
