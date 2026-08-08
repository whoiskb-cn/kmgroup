/*
 * KMGroup 生产管理系统 - Vue 通用工具
 *
 * 暴露两个全局函数：
 *   - useDebouncedRef(source, delay)  在 Vue setup() 中使用，返回延迟更新的 ref
 *   - kmDebounce(fn, delay)            通用函数 debounce 包装器（适合包装 axios 调用）
 *
 * 必须在 vue.global.prod.js 之后加载。
 */
(function () {
    'use strict';
    if (typeof Vue === 'undefined') {
        console.warn('[vue_helpers] Vue not loaded; helpers disabled.');
        return;
    }

    function useDebouncedRef(source, delay) {
        var d = (typeof delay === 'number' && delay >= 0) ? delay : 250;
        var debounced = Vue.ref(source.value);
        var timer = null;
        Vue.watch(source, function (newVal) {
            if (timer) clearTimeout(timer);
            timer = setTimeout(function () {
                debounced.value = newVal;
            }, d);
        });
        return debounced;
    }

    function kmDebounce(fn, delay) {
        var d = (typeof delay === 'number' && delay >= 0) ? delay : 250;
        var timer = null;
        return function () {
            var ctx = this;
            var args = arguments;
            if (timer) clearTimeout(timer);
            timer = setTimeout(function () { fn.apply(ctx, args); }, d);
        };
    }

    window.useDebouncedRef = useDebouncedRef;
    window.kmDebounce = kmDebounce;

    /* ============================================================
     * kmToast(message, type, duration)
     * 全局轻提示（顶部居中毛玻璃卡片，风格与系统一致，16px 正文字号）
     *   type: 'success' | 'error' | 'warning' | 'info'（默认 info）
     *   duration: 自动消失毫秒数（默认 error 6000，其余 3200）
     * 用法：kmToast('保存成功', 'success');  kmToast('保存失败：xxx', 'error');
     * ============================================================ */
    var TOAST_COLORS = {
        success: '#10b981',
        error: '#ef4444',
        warning: '#f59e0b',
        info: '#818cf8'
    };
    var TOAST_ICONS = {
        success: '<svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" stroke-width="3" stroke-linecap="round" stroke-linejoin="round"><path d="M20 6L9 17l-5-5"/></svg>',
        error: '<svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" stroke-width="3" stroke-linecap="round"><path d="M18 6L6 18M6 6l12 12"/></svg>',
        warning: '<svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" stroke-width="3" stroke-linecap="round" stroke-linejoin="round"><path d="M12 9v4m0 4h.01"/><path d="M10.3 3.9L1.8 18a2 2 0 001.7 3h17a2 2 0 001.7-3L13.7 3.9a2 2 0 00-3.4 0z"/></svg>',
        info: '<svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" stroke-width="3" stroke-linecap="round"><path d="M12 16v-5m0-4h.01"/><circle cx="12" cy="12" r="9" stroke-width="2"/></svg>'
    };

    function kmToast(message, type, duration) {
        var t = TOAST_COLORS[type] ? type : 'info';
        var color = TOAST_COLORS[t];
        var ms = (typeof duration === 'number' && duration > 0) ? duration : (t === 'error' ? 6000 : 3200);

        if (!document.getElementById('km-toast-style')) {
            var st = document.createElement('style');
            st.id = 'km-toast-style';
            st.textContent = '@keyframes kmToastIn{from{opacity:0;transform:translateY(-12px) scale(0.96)}to{opacity:1;transform:translateY(0) scale(1)}}';
            document.head.appendChild(st);
        }
        var container = document.getElementById('km-toast-container');
        if (!container) {
            container = document.createElement('div');
            container.id = 'km-toast-container';
            container.style.cssText = 'position:fixed;top:24px;left:50%;transform:translateX(-50%);z-index:99999;display:flex;flex-direction:column;align-items:center;gap:10px;pointer-events:none;width:max-content;max-width:min(520px,calc(100vw - 32px));';
            document.body.appendChild(container);
        }

        var safeMsg = String(message == null ? '' : message)
            .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
            .replace(/"/g, '&quot;').replace(/'/g, '&#39;');

        var el = document.createElement('div');
        el.style.cssText = 'pointer-events:auto;display:flex;align-items:flex-start;gap:12px;padding:14px 18px;border-radius:14px;'
            + 'background:rgba(22,23,29,0.92);backdrop-filter:blur(16px);-webkit-backdrop-filter:blur(16px);'
            + 'border:1px solid rgba(255,255,255,0.08);box-shadow:0 8px 30px rgba(0,0,0,0.45);'
            + 'color:#e2e8f0;font-size:16px;line-height:1.5;animation:kmToastIn 0.25s ease;';
        el.innerHTML = '<div style="flex-shrink:0;width:24px;height:24px;border-radius:50%;display:flex;align-items:center;justify-content:center;background:' + color + '26;color:' + color + '">' + TOAST_ICONS[t] + '</div>'
            + '<div style="flex:1;min-width:0;word-break:break-word;">' + safeMsg + '</div>'
            + '<button type="button" style="flex-shrink:0;margin-left:6px;background:none;border:none;color:rgba(255,255,255,0.35);cursor:pointer;font-size:18px;line-height:1;padding:2px;font-family:inherit;" title="关闭">&times;</button>';

        var timer = setTimeout(dismiss, ms);
        el.querySelector('button').addEventListener('click', dismiss);
        container.appendChild(el);

        function dismiss() {
            if (timer) { clearTimeout(timer); timer = null; }
            el.style.transition = 'opacity 0.25s ease, transform 0.25s ease';
            el.style.opacity = '0';
            el.style.transform = 'translateX(24px)';
            setTimeout(function () { el.remove(); }, 260);
        }
        return el;
    }

    var escapeHtml = function (v) {
        return String(v == null ? '' : v)
            .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
            .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
    };

    /* 注入共享样式（toast + 确认弹窗），页面加载即生效，排产页 Vue 弹窗也复用这些类 */
    (function ensureKMStyles() {
        var css = ''
            + '@keyframes kmToastIn{from{opacity:0;transform:translateY(-12px) scale(0.96)}to{opacity:1;transform:translateY(0) scale(1)}}'
            + '@keyframes kmConfirmIn{from{opacity:0;transform:translateY(16px) scale(0.96)}to{opacity:1;transform:translateY(0) scale(1)}}'
            + '@keyframes kmOverlayIn{from{opacity:0}to{opacity:1}}'
            + '.km-confirm-overlay{position:fixed;inset:0;background:rgba(0,0,0,0.72);backdrop-filter:blur(14px);-webkit-backdrop-filter:blur(14px);z-index:200;display:flex;align-items:center;justify-content:center;padding:16px;animation:kmOverlayIn .2s ease;}'
            + '.km-confirm-card{position:relative;width:100%;max-width:400px;background:linear-gradient(165deg,rgba(30,31,42,0.97),rgba(17,18,26,0.97));backdrop-filter:blur(24px);-webkit-backdrop-filter:blur(24px);border:1px solid rgba(255,255,255,0.08);border-radius:14px;padding:26px;animation:kmConfirmIn .3s cubic-bezier(.16,1,.3,1);}'
            + '.km-confirm-close{position:absolute;right:14px;top:14px;width:28px;height:28px;border-radius:8px;border:none;background:rgba(255,255,255,0.05);color:rgba(255,255,255,0.4);font-size:15px;line-height:1;cursor:pointer;transition:all .2s;}'
            + '.km-confirm-close:hover{background:rgba(255,255,255,0.12);color:#fff;}'
            + '.km-confirm-icon{flex-shrink:0;width:48px;height:48px;border-radius:12px;display:flex;align-items:center;justify-content:center;}'
            + '.km-confirm-icon-danger{background:linear-gradient(135deg,rgba(239,68,68,0.28),rgba(239,68,68,0.06));color:#f87171;border:1px solid rgba(239,68,68,0.35);box-shadow:0 0 26px rgba(239,68,68,0.35);}'
            + '.km-confirm-icon-normal{background:linear-gradient(135deg,rgba(99,102,241,0.28),rgba(99,102,241,0.06));color:#a5b4fc;border:1px solid rgba(99,102,241,0.35);box-shadow:0 0 26px rgba(99,102,241,0.30);}'
            + '.km-btn{display:inline-flex;align-items:center;justify-content:center;padding:9px 20px;border-radius:10px;font-size:13px;font-weight:600;cursor:pointer;transition:all .2s;border:none;font-family:inherit;}'
            + '.km-btn-ghost{background:rgba(255,255,255,0.06);border:1px solid rgba(255,255,255,0.10);color:#cbd5e1;}'
            + '.km-btn-ghost:hover{background:rgba(255,255,255,0.12);}'
            + '.km-btn-danger{background:linear-gradient(135deg,#f43f5e,#dc2626);color:#fff;font-weight:700;box-shadow:0 6px 22px rgba(239,68,68,0.4);}'
            + '.km-btn-danger:hover{filter:brightness(1.1);transform:translateY(-1px);}'
            + '.km-btn-primary{background:linear-gradient(135deg,#6366f1,#4f46e5);color:#fff;font-weight:700;box-shadow:0 6px 22px rgba(99,102,241,0.4);}'
            + '.km-btn-primary:hover{filter:brightness(1.1);transform:translateY(-1px);}';
        var st = document.getElementById('km-confirm-style');
        if (!st) {
            st = document.createElement('style');
            st.id = 'km-confirm-style';
            st.textContent = css;
            document.head.appendChild(st);
        }
    })();

    /* ============================================================
     * kmConfirm(message, opts) -> Promise<boolean>
     * 全局确认弹窗（替代原生 confirm，风格与系统一致）
     *   opts: { title, danger, okText, cancelText }
     * 用法：if (!(await kmConfirm('确定删除吗？', { danger: true, okText: '删除' }))) return;
     * ============================================================ */
    function kmConfirm(message, opts) {
        opts = opts || {};
        return new Promise(function (resolve) {
            var danger = opts.danger !== false;
            var okText = opts.okText || '确定';
            var cancelText = opts.cancelText || '取消';
            var cardGlow = danger
                ? 'box-shadow:0 24px 70px rgba(0,0,0,0.65), 0 0 44px rgba(239,68,68,0.22);'
                : 'box-shadow:0 24px 70px rgba(0,0,0,0.65), 0 0 44px rgba(99,102,241,0.20);';
            var iconClass = danger ? 'km-confirm-icon-danger' : 'km-confirm-icon-normal';
            var okClass = danger ? 'km-btn-danger' : 'km-btn-primary';

            var overlay = document.createElement('div');
            overlay.className = 'km-confirm-overlay';
            overlay.innerHTML = '<div class="km-confirm-card" style="' + cardGlow + '">'
                + '<button type="button" class="km-confirm-close" title="关闭">&times;</button>'
                + '<div style="display:flex;align-items:flex-start;gap:14px;">'
                + '<div class="km-confirm-icon ' + iconClass + '">'
                + '<svg width="24" height="24" fill="none" stroke="currentColor" viewBox="0 0 24 24" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M12 9v4m0 4h.01"/><path d="M10.3 3.9L1.8 18a2 2 0 001.7 3h17a2 2 0 001.7-3L13.7 3.9a2 2 0 00-3.4 0z"/></svg>'
                + '</div>'
                + '<div style="flex:1;min-width:0;">'
                + '<h3 style="font-size:16px;font-weight:700;color:#f8fafc;letter-spacing:0.3px;margin:0;padding-top:2px;">' + escapeHtml(opts.title || '操作确认') + '</h3>'
                + '<p style="margin:8px 0 0;font-size:13px;color:#cbd5e1;line-height:1.7;word-break:break-word;">' + escapeHtml(message) + '</p>'
                + '</div>'
                + '</div>'
                + '<div style="display:flex;justify-content:flex-end;gap:12px;margin-top:24px;">'
                + '<button type="button" class="km-btn km-btn-ghost">' + escapeHtml(cancelText) + '</button>'
                + '<button type="button" class="km-btn ' + okClass + '">' + escapeHtml(okText) + '</button>'
                + '</div>'
                + '</div>';
            document.body.appendChild(overlay);

            var done = false;
            function finish(result) {
                if (done) return;
                done = true;
                document.removeEventListener('keydown', onKey);
                overlay.style.transition = 'opacity .25s ease';
                overlay.style.opacity = '0';
                setTimeout(function () { overlay.remove(); }, 250);
                resolve(result);
            }
            function onKey(e) { if (e.key === 'Escape') finish(false); }

            overlay.querySelector('.km-confirm-close').addEventListener('click', function () { finish(false); });
            overlay.querySelector('.km-btn-ghost').addEventListener('click', function () { finish(false); });
            overlay.querySelector('.km-btn-danger, .km-btn-primary').addEventListener('click', function () { finish(true); });
            overlay.addEventListener('click', function (e) { if (e.target === overlay) finish(false); });
            document.addEventListener('keydown', onKey);
        });
    }

    window.kmToast = kmToast;
    window.kmConfirm = kmConfirm;
})();
