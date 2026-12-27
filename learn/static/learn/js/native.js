/* App-only touches, when the site runs inside the Describe Android app (Capacitor, see mobile/).
 *
 * On the website this file does nothing. In the app, Capacitor puts window.Capacitor on the
 * page, and this file:
 * - marks <html class="in-app"> so CSS can hide things that only make sense in a browser;
 * - opens Describe links that were tapped elsewhere on the phone (deep links) inside the app;
 * - saves files the page builds itself (the Lab's .zip) through Android's share sheet,
 *   since a WebView can't download blob: links: window.DescribeApp.saveFile(blob, name);
 * - gives a short vibration when something is celebrated (a passed exercise, a correct card).
 * The Android back button goes back a page, and closes the app on the first page (Capacitor's default).
 */
(() => {
  const cap = window.Capacitor;
  if (!cap || !cap.isNativePlatform || !cap.isNativePlatform()) return;
  const plugins = cap.Plugins || {};
  document.documentElement.classList.add('in-app');

  // Deep links: a Describe link tapped in WhatsApp or mail opens that page here.
  const openHere = (url) => {
    try {
      const target = new URL(url);
      if (target.host === location.host && target.href !== location.href) location.href = target.href;
    } catch (e) { /* not a URL */ }
  };
  if (plugins.App) {
    plugins.App.addListener('appUrlOpen', (event) => openHere(event.url));
    if (!sessionStorage.getItem('describe-launch-url-done')) {
      sessionStorage.setItem('describe-launch-url-done', '1');
      plugins.App.getLaunchUrl().then((launch) => { if (launch && launch.url) openHere(launch.url); }).catch(() => {});
    }
  }

  const toBase64 = (blob) => new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(String(reader.result).split(',', 2)[1]);
    reader.onerror = () => reject(reader.error);
    reader.readAsDataURL(blob);
  });

  window.DescribeApp = {
    async saveFile(blob, name) {
      const { Filesystem, Share } = plugins;
      if (!Filesystem || !Share) return false;
      const written = await Filesystem.writeFile({ path: name, data: await toBase64(blob), directory: 'CACHE' });
      await Share.share({ title: name, files: [written.uri] }).catch(() => {});  // closing the sheet is fine
      return true;
    },
  };

  // A short "well done" buzz when the page celebrates (it adds the .celebrate class).
  if (plugins.Haptics) {
    const buzz = () => plugins.Haptics.notification({ type: 'SUCCESS' }).catch(() => {});
    new MutationObserver((changes) => {
      for (const change of changes) {
        if (change.type === 'attributes') {
          if (change.target.classList.contains('celebrate') && !(change.oldValue || '').includes('celebrate')) { buzz(); return; }
        } else {
          for (const node of change.addedNodes) {
            if (node.nodeType === 1 && (node.matches('.celebrate') || node.querySelector('.celebrate'))) { buzz(); return; }
          }
        }
      }
    }).observe(document.documentElement, { subtree: true, childList: true, attributes: true, attributeFilter: ['class'], attributeOldValue: true });
  }
})();
