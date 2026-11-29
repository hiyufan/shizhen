// 页面上的小部件：后台任务的进度卡片、解析失败后的「反馈这个问题」

import { isEnglish, serverMessage, t } from './i18n.js';

import { jobDownload, postJSON } from './api.js';
import { el } from './dom.js';

/** 任务卡片：进度条 + 状态文字，做完换成保存按钮（iPhone 上前面多一个「存到相册」） */
export function jobCard(container, title) {
  const bar = el('div', { class: 'bar-fill' });
  const status = el('small', {}, t('排个队，马上轮到'));
  const card = el('div', { class: 'job' },
    el('div', { class: 'row' }, el('b', {}, title), status),
    el('div', { class: 'bar-track' }, bar));
  container.prepend(card);
  return {
    card,
    update(job) {
      const pct = Math.round((job.progress || 0) * 100);
      bar.style.width = pct + '%';
      const fallback = job.status === 'queued' ? '排个队，马上轮到' : '忙活中';
      status.textContent = serverMessage(job.message || fallback, fallback) + ' ' + pct + '%';
    },
    done(text, job, photos) {
      bar.style.width = '100%';
      const link = el('a', { class: 'btn sm' + (photos ? '' : ' dark'), ...jobDownload(job) }, text);
      status.replaceWith(photos ? el('div', { class: 'group' }, photos, link) : link);
    },
    fail(msg) {
      card.classList.add('err');
      status.textContent = serverMessage(msg);
    },
  };
}

// 服务器只给「修得好」的失败发凭证（解析出错 / 拿到空的 / 不支持 / 超时）；删了、平台限制这些没有反馈按钮。
// 提交后在 GitHub 建 issue，修好了服务器先复测再发邮件，邮箱加密存储、发完即删
export function feedbackBox(ticket) {
  const box = el('div', { class: 'fb' });
  const email = el('input', {
    type: 'email', placeholder: t('邮箱（选填）'), autocomplete: 'email', maxlength: '254', 'aria-label': t('邮箱（选填）'),
  });
  const send = el('button', { class: 'btn sm dark', type: 'submit' }, t('提交反馈'));
  const err = el('p', { class: 'fb-err', hidden: true });
  const form = el('form', { class: 'fb-form', hidden: true },
    el('div', { class: 'fb-row' }, email, send),
    err,
    el('details', { class: 'fb-more' },
      el('summary', {}, t('🔒 加密存储 · 仅用于本次修复通知 · 发送即销毁')),
      el('p', {}, t('邮箱经 HTTPS 传输，服务器以 AES-256 加密保存，只用来告诉你这个问题修好了；')
        + t('邮件发出后立即销毁，最长保留 90 天，不会出现在任何公开位置。'))));
  const open = el('button', {
    class: 'btn sm',
    type: 'button',
    onclick: () => { open.hidden = true; form.hidden = false; email.focus(); },
  }, t('反馈这个问题'));

  form.addEventListener('submit', async (e) => {
    e.preventDefault();
    send.disabled = true;
    err.hidden = true;
    try {
      const r = await postJSON('/api/feedback', { ticket, email: email.value.trim() });
      const head = r.duplicate ? t('这个问题已经有人反馈过，正在修') : t('收到了，谢谢');
      box.replaceChildren(el('p', { class: 'fb-done' }, head + (r.email ? t('，修好后会发邮件告诉你。') : isEnglish ? '.' : '。')));
    } catch (ex) {
      err.textContent = ex.message;
      err.hidden = false;
      send.disabled = false;
    }
  });
  box.append(open, form);
  return box;
}

// 点击下载或保存后，在卡片底部显示一次。用独立的键，让看过旧点星提示的浏览器也能看到赞助入口。
const SUPPORT_KEY = 'sz_support_ask';
const DOWNLOADISH = /下载|存到相册|保存|download|save to photos|save/i;

export function askForSupportAfterDownload(...containers) {
  const handler = (e) => {
    const target = e.target.closest('a, button');
    // 「其他清晰度 ▾」「下载视频 ▾」只是展开菜单
    if (!target || !DOWNLOADISH.test(target.textContent) || target.textContent.includes('▾')) return;
    try {
      if (localStorage.getItem(SUPPORT_KEY)) return;
      localStorage.setItem(SUPPORT_KEY, '1');
    } catch {
      return; // 存不了就不提：没法保证只说一次
    }
    const card = e.currentTarget.firstElementChild || e.currentTarget;
    setTimeout(() => card.append(el('p', { class: 'star-ask' },
      t('觉得好用？ '),
      el('a', { href: 'https://github.com/hiyufan/shizhen', target: '_blank', rel: 'noopener' }, t('GitHub 点个 ★')),
      ' · ',
      el('a', { href: 'https://afdian.com/a/hiyufan', target: '_blank', rel: 'noopener noreferrer' }, t('爱发电支持')))), 1500);
  };
  for (const box of containers) box.addEventListener('click', handler);
}
