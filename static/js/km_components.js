/*
 * KMGroup 生产管理系统 - 公共 Vue 组件
 *
 * 暴露两个全局组件，所有 Vue 应用自动获得：
 *   <km-sidebar current-page="..." :mobile-open="..." @close="..." @logout="...">
 *   <km-header title="..." subtitle="..." @toggle-mobile="...">
 *     <template #actions>...</template>
 *   </km-header>
 *
 * 必须在 vue.global.prod.js 之后、permission.js 之后加载。
 * 通过劫持 Vue.createApp 让每个应用自动注册这两个组件。
 */
(function () {
    'use strict';
    if (typeof Vue === 'undefined') {
        console.warn('[km_components] Vue not loaded; components disabled.');
        return;
    }

    // 菜单项（key 用于 current-page 匹配 + permission.js 隐藏判定）
    var MENU_ITEMS = [
        {
            key: 'search', href: '/static/search.html', label: '搜索查询',
            iconPath: 'M21 21l-6-6m2-5a7 7 0 11-14 0 7 7 0 0114 0z'
        },
        {
            key: 'report', href: '/static/report.html', label: '报表汇总',
            iconPath: 'M9 19v-6a2 2 0 00-2-2H5a2 2 0 00-2 2v6a2 2 0 002 2h2a2 2 0 002-2zm0 0V9a2 2 0 012-2h2a2 2 0 012 2v10m-6 0a2 2 0 002 2h2a2 2 0 002-2m0 0V5a2 2 0 012-2h2a2 2 0 012 2v14a2 2 0 01-2 2h-2a2 2 0 01-2-2z'
        },
        {
            key: 'production', href: '/static/production.html', label: '生产进度',
            iconPath: 'M13 10V3L4 14h7v7l9-11h-7z'
        },
        {
            key: 'schedule', href: '/static/schedule.html', label: '订单排产',
            iconPath: 'M8 7V3m8 4V3m-9 8h10M5 21h14a2 2 0 002-2V7a2 2 0 00-2-2H5a2 2 0 00-2 2v12a2 2 0 002 2z'
        },
        {
            key: 'orders', href: '/static/orders.html', label: '订单管理',
            iconPath: 'M16 11V7a4 4 0 00-8 0v4M5 9h14l1 12H4L5 9z'
        },
        {
            key: 'shipments', href: '/static/shipments.html', label: '出货管理',
            iconPaths: [
                'M9 17a2 2 0 11-4 0 2 2 0 014 0zM19 17a2 2 0 11-4 0 2 2 0 014 0z',
                'M13 16V6a1 1 0 00-1-1H4a1 1 0 00-1 1v10a1 1 0 001 1h1m8-1a1 1 0 01-1 1H9m4-1V8a1 1 0 011-1h2.586a1 1 0 01.707.293l3.414 3.414a1 1 0 01.293.707V16a1 1 0 01-1 1h-1m-6-1a1 1 0 001 1h1M5 17a2 2 0 104 0m-4 0a2 2 0 114 0m6 0a2 2 0 104 0m-4 0a2 2 0 114 0'
            ]
        },
        {
            key: 'outsourcing', href: '/static/outsourcing.html', label: '外协管理',
            iconPath: 'M5 12h14M12 5l7 7-7 7'
        },
        {
            key: 'products', href: '/static/products.html', label: '产品管理',
            iconPath: 'M19 11H5m14 0a2 2 0 012 2v6a2 2 0 01-2 2H5a2 2 0 01-2-2v-6a2 2 0 012-2m14 0V9a2 2 0 00-2-2M5 11V9a2 2 0 012-2m0 0V5a2 2 0 012-2h6a2 2 0 012 2v2M7 7h10'
        },
        {
            key: 'inventory', href: '/static/inventory.html', label: '仓库库存',
            iconPath: 'M20 7l-8-4-8 4m16 0l-8 4m8-4v10l-8 4m0-10L4 7m8 4v10M4 7v10l8 4'
        },
        {
            key: 'users', href: '/static/users.html', label: '系统设置',
            iconPath: 'M16 7a4 4 0 11-8 0 4 4 0 018 0zM12 14a7 7 0 00-7 7h14a7 7 0 00-7-7z'
        }
    ];

    // permission.js 同步隐藏的 4 个页面（hongkong/mainland 角色看不到）
    var HIDDEN_FOR_LIMITED = ['search', 'report', 'production', 'schedule'];
    var LIMITED_ROLES = ['hongkong', 'mainland'];

    var KmSidebar = {
        inheritAttrs: false,
        props: {
            currentPage: { type: String, default: '' },
            mobileOpen: { type: Boolean, default: false }
        },
        emits: ['close-mobile', 'logout'],
        computed: {
            menuItems: function () {
                var role = ((window.KM_PERM && window.KM_PERM.role) || '').toLowerCase();
                if (LIMITED_ROLES.indexOf(role) !== -1) {
                    return MENU_ITEMS.filter(function (m) {
                        return HIDDEN_FOR_LIMITED.indexOf(m.key) === -1;
                    });
                }
                return MENU_ITEMS;
            }
        },
        methods: {
            isActive: function (key) {
                return key === this.currentPage;
            },
            onLogout: function () {
                this.$emit('logout');
            }
        },
        template: [
            '<div v-if="mobileOpen" @click="$emit(\'close-mobile\')" class="fixed inset-0 bg-black/40 z-30 lg:hidden"></div>',
            '<aside :class="[\'fixed inset-y-0 left-0 z-40 w-56 bg-[#14151a] border-r border-white/5 flex flex-col h-full transition-transform duration-300 lg:translate-x-0 lg:static\', mobileOpen ? \'translate-x-0\' : \'-translate-x-full\']">',
            '  <div class="flex items-center gap-3 py-7 px-4 border-b border-white/5 bg-black/40 shrink-0">',
            '    <img src="/static/kmgroup.png" class="w-[4.5rem] h-auto object-contain drop-shadow-[0_0_15px_rgba(99,102,241,0.3)]" alt="Logo">',
            '    <div class="flex flex-col text-left min-w-0">',
            '      <div class="text-white font-black text-[1.65rem] leading-none tracking-tight mb-1 whitespace-nowrap">KMGroup</div>',
            '      <div class="text-indigo-400 text-[10px] font-bold tracking-[0.01em] opacity-95 whitespace-nowrap max-w-[6.2rem]">生产管理系统</div>',
            '    </div>',
            '  </div>',
            '  <nav class="flex-1 overflow-y-auto px-4 py-8 space-y-1.5">',
            '    <a v-for="m in menuItems" :key="m.key" :href="m.href"',
            '       :class="isActive(m.key) ? \'flex items-center gap-3 px-3 py-2.5 rounded-xl text-sm bg-[#3b82f6] text-white shadow-lg shadow-blue-500/20\' : \'flex items-center gap-3 px-3 py-2.5 rounded-xl text-sm text-slate-400 hover:text-white hover:bg-[#3b82f6]/20 transition-all duration-300\'">',
            '      <svg class="w-5 h-5" fill="none" stroke="currentColor" viewBox="0 0 24 24">',
            '        <template v-if="m.iconPaths">',
            '          <path v-for="(d, i) in m.iconPaths" :key="i" stroke-linecap="round" stroke-linejoin="round" stroke-width="2" :d="d"></path>',
            '        </template>',
            '        <path v-else stroke-linecap="round" stroke-linejoin="round" stroke-width="2" :d="m.iconPath"></path>',
            '      </svg>',
            '      {{ m.label }}',
            '    </a>',
            '  </nav>',
            '  <div class="p-4 border-t border-white/5 mt-auto">',
            '    <div class="flex items-center gap-2">',
            '      <button type="button" data-km-theme-toggle class="shrink-0 p-2.5 rounded-xl text-slate-400 hover:text-indigo-400 hover:bg-indigo-500/10 transition-colors border border-white/10">',
            '        <svg class="w-4 h-4" fill="none" stroke="currentColor" viewBox="0 0 24 24">',
            '          <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M12 3v2m0 14v2m9-9h-2M5 12H3m15.364 6.364l-1.414-1.414M7.05 7.05 5.636 5.636m12.728 0L16.95 7.05M7.05 16.95l-1.414 1.414M12 16a4 4 0 100-8 4 4 0 000 8z"></path>',
            '        </svg>',
            '      </button>',
            '      <button @click="onLogout" class="flex-1 flex items-center justify-center gap-2 px-4 py-2.5 rounded-xl text-sm font-medium text-slate-400 hover:text-red-400 hover:bg-red-500/10 transition-colors">退出系统</button>',
            '    </div>',
            '  </div>',
            '</aside>'
        ].join('\n')
    };

    var KmHeader = {
        props: {
            title: { type: String, required: true },
            subtitle: { type: String, default: '' }
        },
        emits: ['toggle-mobile'],
        template: [
            '<header class="shrink-0 border-b border-white/5 px-6 py-3 md:h-16 md:py-0 lg:px-8 bg-[#0d0d12]/80 backdrop-blur-md z-20">',
            '  <div class="w-full h-full flex flex-col justify-center">',
            '    <div class="flex items-center justify-between">',
            '      <div class="flex items-center gap-4">',
            '        <button @click="$emit(\'toggle-mobile\')" class="p-2 -ml-2 text-slate-400 hover:text-white rounded-lg hover:bg-white/5 transition-colors lg:hidden">',
            '          <svg class="w-6 h-6" fill="none" stroke="currentColor" viewBox="0 0 24 24"><path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M4 6h16M4 12h16M4 18h16"></path></svg>',
            '        </button>',
            '        <div>',
            '          <h1 class="text-xl font-black text-white tracking-tight">{{ title }}</h1>',
            '          <div v-if="subtitle" class="hidden lg:block text-[9px] text-indigo-400 mt-0.5 uppercase tracking-[0.2em] font-bold opacity-80">{{ subtitle }}</div>',
            '        </div>',
            '      </div>',
            '      <div class="flex items-center gap-3">',
            '        <slot name="actions"></slot>',
            '      </div>',
            '    </div>',
            '    <div v-if="$slots[\'mobile-extra\']" class="mt-2 lg:hidden">',
            '      <slot name="mobile-extra"></slot>',
            '    </div>',
            '  </div>',
            '</header>'
        ].join('\n')
    };

    // 劫持 Vue.createApp，让每个应用自动注册组件
    var origCreateApp = Vue.createApp;
    Vue.createApp = function () {
        var app = origCreateApp.apply(this, arguments);
        app.component('km-sidebar', KmSidebar);
        app.component('km-header', KmHeader);
        return app;
    };
})();
