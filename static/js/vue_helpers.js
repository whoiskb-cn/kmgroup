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
})();
