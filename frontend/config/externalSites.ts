export const externalSites = [
  { path: '/third-party/map', name: '煲览全国', icon: 'GlobalOutlined', url: 'https://map.bzgteam.cn/' },
  { path: '/third-party/shop-group', name: '万店齐发', icon: 'ShopOutlined', url: 'https://shop-group.bzgteam.cn/v2/stores' },
  { path: '/third-party/bi', name: '珠脑', icon: 'BarChartOutlined', url: 'https://bi.bzgteam.com/', brand: 'zhunao' },
  { path: '/ai-tools/chatgpt', name: 'ChatGPT', icon: 'MessageOutlined', url: 'https://chatgpt.com/', brand: 'chatgpt' },
  { path: '/ai-tools/gemini', name: 'Gemini', icon: 'MessageOutlined', url: 'https://gemini.google.com/app', brand: 'gemini' },
  { path: '/ai-tools/deepseek', name: 'DeepSeek', icon: 'MessageOutlined', url: 'https://www.deepseek.com/', brand: 'deepseek' },
  { path: '/ai-tools/kimi', name: 'Kimi', icon: 'MessageOutlined', url: 'https://www.kimi.com/', brand: 'kimi' },
] as const;

export function findExternalSite(path?: string) {
  return externalSites.find(site => site.path === path);
}
