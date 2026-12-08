import { defineConfig } from 'vitepress'

const repository = 'https://github.com/felix-1991/e2e-web'

export default defineConfig({
  lang: 'zh-CN',
  title: 'e2e-web',
  description: '精准定位与自然语言并行的 Python Playwright 同步网页自动化 SDK',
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
        text: '使用指南',
        activeMatch: '^/guide/(?!quickstart)',
        items: [
          { text: '定位器与确定性断言', link: '/guide/locators' },
          { text: '用自然语言操作页面', link: '/guide/agent' },
          { text: '缓存、证据与隐私', link: '/guide/caching' },
          { text: '接入测试项目', link: '/guide/testing' },
          { text: '常见问题与排错', link: '/guide/troubleshooting' },
        ],
      },
      { text: 'SDK 参考', link: '/usage', activeMatch: '^/usage' },
      {
        text: 'v0.3.0',
        items: [
          { text: '可运行示例集', link: `${repository}/blob/main/examples/README.md` },
          { text: '能力对照 (ALIGNMENT)', link: `${repository}/blob/main/ALIGNMENT.md` },
          { text: 'GitHub 仓库', link: repository },
        ],
      },
    ],
    sidebar: [
      {
        text: '入门上手',
        items: [
          { text: '安装并运行首个用例', link: '/guide/quickstart' },
          { text: '定位器与确定性断言', link: '/guide/locators' },
        ],
      },
      {
        text: 'AI Agent 与工程实践',
        items: [
          { text: '用自然语言操作页面', link: '/guide/agent' },
          { text: '缓存、证据与隐私', link: '/guide/caching' },
          { text: '接入测试项目', link: '/guide/testing' },
          { text: '常见问题与排错', link: '/guide/troubleshooting' },
        ],
      },
      {
        text: 'API 与进阶参考',
        items: [
          { text: 'SDK 使用参考', link: '/usage' },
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
    sidebarMenuLabel: '文档导航',
    returnToTopLabel: '返回顶部',
    darkModeSwitchLabel: '外观',
    lightModeSwitchTitle: '切换到浅色模式',
    darkModeSwitchTitle: '切换到深色模式',
    docFooter: {
      prev: '上一篇',
      next: '下一篇',
    },
    footer: {
      message: '基于 Python Playwright 的同步网页自动化与 Agent SDK',
      copyright: 'e2e-web · 适用于 Python 脚本、pytest 与 unittest',
    },
    socialLinks: [{ icon: 'github', link: repository }],
  },
})
