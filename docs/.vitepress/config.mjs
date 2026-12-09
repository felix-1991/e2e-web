import { defineConfig } from 'vitepress'

const repository = 'https://github.com/felix-1991/e2e-web'

export default defineConfig({
  lang: 'zh-CN',
  title: 'e2e-web',
  description: 'AI 语义驱动与工程化 Playwright 融合的 Python 网页自动化 SDK',
  cleanUrls: true,
  head: [
    ['link', { rel: 'icon', type: 'image/svg+xml', href: '/logo.svg' }],
  ],
  themeConfig: {
    logo: '/logo.svg',
    siteTitle: 'e2e-web',
    nav: [
      { text: '快速开始', link: '/guide/quickstart', activeMatch: '^/guide/quickstart' },
      {
        text: '指南',
        activeMatch: '^/guide/(?!quickstart)',
        items: [
          { text: 'AI 语义模式', link: '/guide/agent' },
          { text: '定位与页面控制', link: '/guide/locators' },
          { text: '断言与等待', link: '/guide/assertions' },
          { text: '结构化提取', link: '/guide/extraction' },
          { text: '缓存与隐私', link: '/guide/caching' },
          { text: '接入测试框架', link: '/guide/testing' },
          { text: '排错指南', link: '/guide/troubleshooting' },
        ],
      },
      { text: 'SDK 参考', link: '/usage', activeMatch: '^/usage' },
      {
        text: 'v0.3.0',
        items: [
          { text: '可运行示例', link: `${repository}/blob/main/examples/README.md` },
          { text: '能力对照', link: `${repository}/blob/main/ALIGNMENT.md` },
          { text: 'GitHub', link: repository },
        ],
      },
    ],
    sidebar: [
      {
        text: '入门',
        collapsed: false,
        items: [
          { text: '快速开始', link: '/guide/quickstart' },
          { text: 'AI 语义模式', link: '/guide/agent' },
        ],
      },
      {
        text: '核心能力',
        collapsed: false,
        items: [
          { text: '定位与页面控制', link: '/guide/locators' },
          { text: '断言与等待', link: '/guide/assertions' },
          { text: '结构化提取', link: '/guide/extraction' },
        ],
      },
      {
        text: '工程实践',
        collapsed: false,
        items: [
          { text: '缓存与隐私', link: '/guide/caching' },
          { text: '接入测试框架', link: '/guide/testing' },
          { text: '排错指南', link: '/guide/troubleshooting' },
        ],
      },
      {
        text: '参考',
        collapsed: false,
        items: [
          { text: 'SDK 参考', link: '/usage' },
        ],
      },
    ],
    search: {
      provider: 'local',
      options: {
        translations: {
          button: { buttonText: '搜索文档', buttonAriaLabel: '搜索文档' },
          modal: {
            noResultsText: '没有找到相关内容',
            resetButtonTitle: '清除搜索条件',
            footer: { selectText: '选择', navigateText: '切换', closeText: '关闭' },
          },
        },
      },
    },
    outline: {
      level: [2, 3],
      label: '本页目录',
    },
    sidebarMenuLabel: '目录',
    returnToTopLabel: '返回顶部',
    darkModeSwitchLabel: '外观',
    lightModeSwitchTitle: '切换到浅色模式',
    darkModeSwitchTitle: '切换到深色模式',
    docFooter: {
      prev: '上一篇',
      next: '下一篇',
    },
    footer: {
      message: '基于 Python Playwright 的 AI 语义自动化与工程化同步 SDK',
      copyright: 'e2e-web',
    },
    socialLinks: [{ icon: 'github', link: repository }],
  },
})
