/* 离线页面资源：在线时优先取最新页面，断网时回退到已缓存副本（设计大纲 9.1、9.2）。
   比赛数据不在这里缓存：提交结果以服务器为准，未提交记录保存在 IndexedDB。 */
const CACHE = 'stss-shell-v149';
const SHELL = [
  '/', '/index.html', '/display.html', '/print.html', '/css/app.css', '/manifest.webmanifest',
  '/favicon.svg', '/favicon.ico',
  '/js/main.js', '/js/api.js', '/js/store.js', '/js/ui.js', '/js/labels.js', '/js/scoring.js',
  '/js/dateTime.js', '/js/display.js', '/js/displaySync.js', '/js/print.js',
  '/js/workspaceContext.js',
  '/js/originReset.js',
  '/js/autoSchedule.js',
  '/js/individualDraw.js',
  '/js/bracketLayout.js', '/js/submit.js', '/js/pendingRequests.js',
  '/js/enrollmentImport.js',
  '/js/registrationId.js', '/js/schoolRegistrationModel.js', '/js/views/schoolRegistration.js',
  '/js/registrationDelete.js', '/js/personEditor.js',
  '/js/schoolRegistrationDirectory.js',
  '/js/schoolRegistrationImport.js',
  '/js/athletePicker.js', '/vendor/tom-select/tom-select.base.min.js',
  '/vendor/tom-select/tom-select.default.min.css',
  '/js/permissions.js', '/js/recordingOwner.js', '/js/scheduleStageModel.js', '/js/groupNames.js',
  '/js/groupDraw.js',
  '/js/drawDisplayModel.js', '/js/drawDisplay.js',
  '/js/resultImport.js',
  '/js/setupModel.js',
  '/js/teamRules.js', '/js/teamRulesEditor.js', '/js/stageRulesEditor.js',
  '/js/views/dashboard.js', '/js/views/setup.js', '/js/views/catalog.js', '/js/views/schedule.js',
  '/js/views/workspace.js',
  '/js/views/field.js',
  '/js/views/scoring.js', '/js/views/matchAdmin.js', '/js/views/individual.js',
  '/js/views/review.js', '/js/views/results.js', '/js/views/bracket.js',
  '/js/views/registrationHistory.js', '/js/views/school.js', '/js/views/admin.js', '/js/views/displayAdmin.js',
];

self.addEventListener('install', (event) => {
  event.waitUntil(caches.open(CACHE).then((cache) => cache.addAll(SHELL)).then(() => self.skipWaiting()));
});

self.addEventListener('activate', (event) => {
  event.waitUntil(
    caches.keys().then((keys) => Promise.all(keys.filter((k) => k !== CACHE).map((k) => caches.delete(k))))
      .then(() => self.clients.claim()),
  );
});

self.addEventListener('fetch', (event) => {
  const url = new URL(event.request.url);
  if (event.request.method !== 'GET') return;
  if (url.origin !== self.location.origin) return;
  if (url.pathname.startsWith('/api/')) return;   // 接口不缓存
  const displayShell = url.pathname === '/display.html' || url.pathname === '/js/display.js';

  event.respondWith(
    fetch(event.request).then((resp) => {
      if (resp.ok) {
        const copy = resp.clone();
        caches.open(CACHE).then((cache) => cache.put(event.request, copy));
      }
      return resp;
    }).catch(() => caches.match(event.request).then((hit) => hit
      || (displayShell ? caches.match('/display.html') : caches.match('/index.html')))),
  );
});
