/*
 * KMGroup production management - shared Vue components
 */
(function () {
    'use strict';

    if (typeof Vue === 'undefined') {
        console.warn('[km_components] Vue not loaded; components disabled.');
        return;
    }

    var inventoryIcon = 'M20 7l-8-4-8 4m16 0l-8 4m8-4v10l-8 4m0-10L4 7m8 4v10M4 7v10l8 4';

    var MENU_ITEMS = [
        { key: 'search', href: '/static/search.html', label: '搜索查询', iconPath: 'M21 21l-6-6m2-5a7 7 0 11-14 0 7 7 0 0114 0z' },
        { key: 'report', href: '/static/report.html', label: '报表汇总', iconPath: 'M9 19v-6a2 2 0 00-2-2H5a2 2 0 00-2 2v6a2 2 0 002 2h2a2 2 0 002-2zm0 0V9a2 2 0 012-2h2a2 2 0 012 2v10m-6 0a2 2 0 002 2h2a2 2 0 002-2m0 0V5a2 2 0 012-2h2a2 2 0 012 2v14a2 2 0 01-2 2h-2a2 2 0 01-2-2z' },
        { key: 'production', href: '/static/production.html', label: '生产进度', iconPath: 'M13 10V3L4 14h7v7l9-11h-7z' },
        { key: 'schedule', href: '/static/schedule.html', label: '订单排产', iconPath: 'M8 7V3m8 4V3m-9 8h10M5 21h14a2 2 0 002-2V7a2 2 0 00-2-2H5a2 2 0 00-2 2v12a2 2 0 002 2z' },
        { key: 'orders', href: '/static/orders.html', label: '订单管理', iconPath: 'M16 11V7a4 4 0 00-8 0v4M5 9h14l1 12H4L5 9z' },
        {
            key: 'shipments',
            href: '/static/shipments.html',
            label: '出货管理',
            iconPaths: [
                'M9 17a2 2 0 11-4 0 2 2 0 014 0zM19 17a2 2 0 11-4 0 2 2 0 014 0z',
                'M13 16V6a1 1 0 00-1-1H4a1 1 0 00-1 1v10a1 1 0 001 1h1m8-1a1 1 0 01-1 1H9m4-1V8a1 1 0 011-1h2.586a1 1 0 01.707.293l3.414 3.414a1 1 0 01.293.707V16a1 1 0 01-1 1h-1m-6-1a1 1 0 001 1h1M5 17a2 2 0 104 0m-4 0a2 2 0 114 0m6 0a2 2 0 104 0m-4 0a2 2 0 114 0'
            ]
        },
        { key: 'outsourcing', href: '/static/outsourcing.html', label: '外协管理', iconPath: 'M5 12h14M12 5l7 7-7 7' },
        { key: 'products', href: '/static/products.html', label: '产品管理', iconPath: 'M19 11H5m14 0a2 2 0 012 2v6a2 2 0 01-2 2H5a2 2 0 01-2-2v-6a2 2 0 012-2m14 0V9a2 2 0 00-2-2M5 11V9a2 2 0 012-2m0 0V5a2 2 0 012-2h6a2 2 0 012 2v2M7 7h10' },
        {
            key: 'inventory_group',
            label: '库存管理',
            iconPath: inventoryIcon,
            children: [
                { key: 'inventory', href: '/static/inventory.html', label: '产品库存', iconPath: 'M20 7l-8-4-8 4m16 0v10l-8 4m8-14l-8 4m0 10L4 17V7m8 4v10' },
                { key: 'material_inventory', href: '/static/material_inventory.html', label: '材料库存', iconPath: 'M4 7h16M4 12h16M4 17h16M7 4h10a2 2 0 012 2v12a2 2 0 01-2 2H7a2 2 0 01-2-2V6a2 2 0 012-2z' }
            ]
        },
        { key: 'operation_logs', href: '/static/operation_logs.html', label: '操作记录', iconPath: 'M9 12h6m-6 4h6m2 5H7a2 2 0 01-2-2V5a2 2 0 012-2h5.586a1 1 0 01.707.293l5.414 5.414A1 1 0 0119 9.414V19a2 2 0 01-2 2z' },
        { key: 'users', href: '/static/users.html', label: '系统设置', iconPath: 'M16 7a4 4 0 11-8 0 4 4 0 018 0zM12 14a7 7 0 00-7 7h14a7 7 0 00-7-7z' }
    ];

    var HIDDEN_FOR_LIMITED = ['search', 'report', 'production', 'schedule'];
    var LIMITED_ROLES = ['hongkong', 'mainland'];

    function groupContainsActive(item, activeKey) {
        return !!(item.children || []).find(function (child) {
            return child.key === activeKey;
        });
    }

    var KmSidebar = {
        inheritAttrs: false,
        props: {
            currentPage: { type: String, default: '' },
            mobileOpen: { type: Boolean, default: false }
        },
        emits: ['close-mobile', 'logout'],
        data: function () {
            return {
                collapsed: localStorage.getItem('km_sidebar_collapsed') === 'true',
                mounted: false,
                clickedKey: null,
                expandedGroups: {
                    inventory_group: false
                }
            };
        },
        mounted: function () {
            var self = this;
            var inventoryGroup = MENU_ITEMS.find(function (item) { return item.key === 'inventory_group'; });
            if (groupContainsActive(inventoryGroup || {}, this.currentPage)) {
                this.expandedGroups.inventory_group = true;
            }
            requestAnimationFrame(function () {
                requestAnimationFrame(function () {
                    self.mounted = true;
                });
            });
        },
        computed: {
            activeKey: function () {
                return this.clickedKey || this.currentPage;
            },
            menuItems: function () {
                var role = ((window.KM_PERM && window.KM_PERM.role) || '').toLowerCase();
                var items = MENU_ITEMS;
                if (LIMITED_ROLES.indexOf(role) !== -1) {
                    items = items.filter(function (item) {
                        if (item.children) return true;
                        return HIDDEN_FOR_LIMITED.indexOf(item.key) === -1;
                    });
                }
                return items;
            }
        },
        methods: {
            isActive: function (key) {
                return key === this.activeKey;
            },
            isGroupActive: function (item) {
                return false;
            },
            onMenuClick: function (key) {
                this.clickedKey = key;
            },
            onLogout: function () {
                this.$emit('logout');
            },
            toggleCollapse: function () {
                this.collapsed = !this.collapsed;
                localStorage.setItem('km_sidebar_collapsed', this.collapsed);
            },
            toggleGroup: function (key) {
                this.expandedGroups[key] = !this.expandedGroups[key];
            }
        },
        template: [
            '<div v-if="mobileOpen" @click="$emit(\'close-mobile\')" class="fixed inset-0 bg-black/40 z-30 lg:hidden"></div>',
            '<aside :class="[\'fixed inset-y-0 left-0 z-40 bg-[#14151a] border-r border-white/5 flex flex-col h-full lg:translate-x-0 lg:static\', mobileOpen ? \'translate-x-0\' : \'-translate-x-full\', collapsed ? \'w-16\' : \'w-56\', mounted ? \'transition-all duration-300\' : \'\']">',
            '  <div class="flex items-center gap-3 py-7 px-4 border-b border-white/5 bg-black/40 shrink-0">',
            '    <img src="/static/kmgroup.png" :class="collapsed ? \'w-8 mx-auto\' : \'w-[4.5rem]\'" class="h-auto object-contain drop-shadow-[0_0_15px_rgba(99,102,241,0.3)] transition-all duration-300" alt="Logo">',
            '    <div v-show="!collapsed" class="flex flex-col text-left min-w-0">',
            '      <div class="text-white font-black text-[1.65rem] leading-none tracking-tight mb-1 whitespace-nowrap">KMGroup</div>',
            '      <div class="text-indigo-400 text-[10px] font-bold tracking-[0.01em] opacity-95 whitespace-nowrap max-w-[6.2rem]">生产管理系统</div>',
            '    </div>',
            '  </div>',
            '  <nav class="flex-1 overflow-y-auto px-4 py-8 space-y-1.5">',
            '    <template v-for="m in menuItems" :key="m.key">',
            '      <a v-if="!m.children" :href="m.href" @click="onMenuClick(m.key)" :title="collapsed ? m.label : \'\'" :style="collapsed ? \'display:flex!important;align-items:center!important;justify-content:center!important;\' : \'\'"',
            '         :class="[(collapsed ? \'flex items-center justify-center\' : \'flex items-center gap-3\'), \'km-sidebar-link px-3 py-2.5 rounded-xl text-sm\', isActive(m.key) ? \'km-sidebar-link-active shadow-lg shadow-blue-500/20\' : \'km-sidebar-link-idle\']">',
            '        <svg class="w-5 h-5 shrink-0" fill="none" stroke="currentColor" viewBox="0 0 24 24">',
            '          <template v-if="m.iconPaths">',
            '            <path v-for="(d, i) in m.iconPaths" :key="i" stroke-linecap="round" stroke-linejoin="round" stroke-width="2" :d="d"></path>',
            '          </template>',
            '          <path v-else stroke-linecap="round" stroke-linejoin="round" stroke-width="2" :d="m.iconPath"></path>',
            '        </svg>',
            '        <span v-show="!collapsed" class="flex-1 text-left">{{ m.label }}</span>',
            '        <span v-show="!collapsed" class="w-4 h-4 shrink-0" aria-hidden="true"></span>',
            '      </a>',
            '      <div v-else class="space-y-1">',
            '        <button type="button" @click="collapsed ? null : toggleGroup(m.key)" :title="collapsed ? m.label : \'\'"',
            '          :class="[(collapsed ? \'flex items-center justify-center\' : \'flex items-center gap-3\'), \'w-full km-sidebar-link px-3 py-2.5 rounded-xl text-sm\', isGroupActive(m) ? \'km-sidebar-link-active shadow-lg shadow-blue-500/20\' : \'km-sidebar-link-idle\']">',
            '          <svg class="w-5 h-5 shrink-0" fill="none" stroke="currentColor" viewBox="0 0 24 24">',
            '            <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" :d="m.iconPath"></path>',
            '          </svg>',
            '          <span v-show="!collapsed" class="flex-1 text-left">{{ m.label }}</span>',
            '          <svg v-show="!collapsed" :class="expandedGroups[m.key] ? \'rotate-90\' : \'\'" class="w-4 h-4 shrink-0 transition-transform duration-200" fill="none" stroke="currentColor" viewBox="0 0 24 24">',
            '            <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M9 5l7 7-7 7"></path>',
            '          </svg>',
            '        </button>',
            '        <div v-show="!collapsed && expandedGroups[m.key]" class="space-y-1">',
            '          <a v-for="child in m.children" :key="child.key" :href="child.href" @click="onMenuClick(child.key)"',
            '             :class="[\'km-sidebar-link px-3 py-2.5 rounded-xl text-sm transition-colors\', (collapsed ? \'flex items-center justify-center\' : \'flex items-center gap-3\'), isActive(child.key) ? \'km-sidebar-link-active shadow-lg shadow-blue-500/20\' : \'km-sidebar-link-idle hover:bg-white/5\']">',
            '            <svg class="w-5 h-5 shrink-0" fill="none" stroke="currentColor" viewBox="0 0 24 24">',
            '              <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" :d="child.iconPath"></path>',
            '            </svg>',
            '            <span v-show="!collapsed" class="flex-1 text-left">{{ child.label }}</span>',
            '          </a>',
            '        </div>',
            '      </div>',
            '    </template>',
            '  </nav>',
            '  <div class="p-4 border-t border-white/5 mt-auto">',
            '    <div :class="collapsed ? \'flex flex-col items-center gap-2\' : \'flex items-center gap-2\'">',
            '      <button type="button" data-km-theme-toggle :class="collapsed ? \'w-full\' : \'shrink-0\'" class="p-2.5 rounded-xl text-slate-400 hover:text-indigo-400 hover:bg-indigo-500/10 transition-colors">',
            '        <svg class="w-4 h-4 mx-auto" fill="none" stroke="currentColor" viewBox="0 0 24 24">',
            '          <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M12 3v2m0 14v2m9-9h-2M5 12H3m15.364 6.364l-1.414-1.414M7.05 7.05 5.636 5.636m12.728 0L16.95 7.05M7.05 16.95l-1.414 1.414M12 16a4 4 0 100-8 4 4 0 000 8z"></path>',
            '        </svg>',
            '      </button>',
            '      <button @click="toggleCollapse" :aria-label="collapsed ? \'展开菜单\' : \'收起菜单\'" :class="collapsed ? \'w-full p-2.5\' : \'shrink-0 p-2.5\'" class="hidden lg:flex items-center justify-center rounded-xl text-slate-400 hover:text-indigo-400 hover:bg-indigo-500/10 transition-colors" :title="collapsed ? \'展开菜单\' : \'收起菜单\'">',
            '        <svg :class="collapsed ? \'rotate-180\' : \'\'" class="w-4 h-4 transition-transform duration-300" fill="none" stroke="currentColor" viewBox="0 0 24 24">',
            '          <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M11 19l-7-7 7-7m8 14l-7-7 7-7"></path>',
            '        </svg>',
            '      </button>',
            '      <button @click="onLogout" aria-label="退出系统" :class="collapsed ? \'w-full p-2.5\' : \'flex-1 px-4 py-2.5\'" class="flex items-center justify-center gap-2 rounded-xl text-sm font-medium text-slate-400 hover:text-red-400 hover:bg-red-500/10 transition-colors" :title="collapsed ? \'退出系统\' : \'\'">',
            '        <svg v-if="collapsed" class="w-4 h-4" fill="none" stroke="currentColor" viewBox="0 0 24 24">',
            '          <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M17 16l4-4m0 0l-4-4m4 4H7m6 4v1a3 3 0 01-3 3H6a3 3 0 01-3-3V7a3 3 0 013-3h4a3 3 0 013 3v1"></path>',
            '        </svg>',
            '        <span v-show="!collapsed">退出系统</span>',
            '      </button>',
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
            '        <button @click="$emit(\'toggle-mobile\')" aria-label="打开菜单" class="p-2 -ml-2 text-slate-400 hover:text-white rounded-lg hover:bg-white/5 transition-colors lg:hidden">',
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

    var origCreateApp = Vue.createApp;
    Vue.createApp = function () {
        var app = origCreateApp.apply(this, arguments);
        app.component('km-sidebar', KmSidebar);
        app.component('km-header', KmHeader);
        return app;
    };
})();
