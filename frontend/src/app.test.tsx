import { fireEvent, render, renderHook, screen, within } from '@testing-library/react';
import { getMenuData } from '@ant-design/pro-components';
import { getMatchMenu } from '@umijs/route-utils';
import { MemoryRouter } from 'react-router-dom';
import { expect, it, vi } from 'vitest';
import routes from '../config/routes';
import { externalSites } from '../config/externalSites';
import { layout } from './app';
import ExternalSitePage from './pages/ExternalSitePage';

it('微信小程序菜单位于腾讯云管理上方，详情页归属对应菜单', () => {
  const { result } = renderHook(() => layout({}));
  const { menuData } = getMenuData(routes, undefined, undefined, result.current.menuDataRender);
  const visiblePages = menuData.slice(0, 5).map(group => ({
    name: group.name,
    pages: group.children?.filter(page => !page.hideInMenu).map(page => page.name),
  }));
  expect(visiblePages).toEqual([
    { name: '组织管理', pages: ['组织架构', '组织同步', '飞书事件', '变更记录', '配置中心'] },
    { name: '门店管理', pages: ['门店'] },
    { name: '微信小程序', pages: ['组件用量'] },
    { name: '腾讯云管理', pages: ['账号管理', '费用看板', '数据采集'] },
    { name: '系统管理', pages: ['京东授权', '管理设置', '系统信息'] },
  ]);
  for (const [path, parent, page] of [
    ['/svg-inspections', '/ai-tools', '/svg-inspections'],
    ['/employees/123', '/organization-management', '/organization'],
    ['/sync/jobs/123', '/organization-management', '/sync'],
    ['/feishu-events/123', '/organization-management', '/feishu-events'],
    ['/organization-config', '/organization-management', '/organization-config'],
    ['/tencent/accounts/123/balance', '/tencent-management', '/tencent/accounts'],
  ]) {
    const selected = getMatchMenu(path, menuData, true).map(item => item.key);
    expect(selected).toEqual(expect.arrayContaining([parent, page]));
  }
});

it('第三方系统和 AI工具使用对应的嵌入页或浏览器入口页', () => {
  const { result } = renderHook(() => layout({}));
  const { menuData } = getMenuData(routes, undefined, undefined, result.current.menuDataRender);
  expect(menuData.find(group => group.name === '第三方系统')?.children?.map(page => page.name)).toEqual(['煲览全国', '万店齐发', '珠脑', '中转站']);
  expect(menuData.find(group => group.name === 'AI工具')?.children?.map(page => page.name)).toEqual(['智商检测', 'ChatGPT', 'Gemini', 'DeepSeek', 'Kimi', 'codex重置追踪']);
  const inspection = menuData.find(group => group.name === 'AI工具')?.children?.find(page => page.path === '/svg-inspections');
  const icon = render(<>{inspection?.icon}</>);
  expect(icon.container.querySelector('svg')?.getAttribute('stroke')).toBe('currentColor');
  icon.unmount();
  const genericLandingUrls = new Map([
    ['中转站', 'https://vibe-coding.top/home'],
    ['codex重置追踪', 'https://codex-resets.com/zh-CN'],
  ]);
  for (const site of externalSites) {
    expect(getMatchMenu(site.path, menuData, true).map(item => item.key)).toContain(site.path);
    const view = render(<MemoryRouter initialEntries={[site.path]}><ExternalSitePage /></MemoryRouter>);
    const frame = screen.queryByTitle(site.name);
    const page = screen.getByRole('region', { name: site.name });
    if (['煲览全国', '万店齐发'].includes(site.name)) {
      expect(frame?.getAttribute('src')).toBe(site.url);
      expect(page.classList.contains('external-site-embedded')).toBe(true);
      expect(within(page).queryByText(site.name)).toBeNull();
    } else {
      expect(frame).toBeNull();
      expect(within(page).getByRole('heading', { name: site.name === '珠脑' ? '珠脑 BI' : site.name })).toBeTruthy();
      if (genericLandingUrls.has(site.name)) {
        expect(page.querySelector('img')).toBeNull();
      } else {
        expect(page.querySelector('img')?.getAttribute('src')).toMatch(/^\/branding\/external\//);
      }
    }
    const open = within(page).getByRole('link', { name: '在浏览器中打开' });
    expect(open.getAttribute('href')).toBe(genericLandingUrls.get(site.name) ?? site.url);
    expect(open.getAttribute('target')).toBe('_blank');
    view.unmount();
  }
});

it('嵌入菜单点击时收起侧栏，浏览器入口菜单显示打开标识并保留桌面侧栏', () => {
  const { result } = renderHook(() => layout({}));
  const renderItem = result.current.menuItemRender;
  if (typeof renderItem !== 'function') throw new Error('菜单渲染函数未配置');
  for (const site of externalSites) {
    const onCollapse = vi.fn();
    const item = { path: site.path, name: site.name, isUrl: false, onClick: onCollapse };
    const view = render(<MemoryRouter>{renderItem(item, <span>{site.name}</span>, {} as never)}</MemoryRouter>);
    const link = screen.getByRole('link', { name: site.name });
    const marker = screen.queryByTitle('需在浏览器中打开');
    expect(screen.getAllByRole('link')).toHaveLength(1);
    expect(link.getAttribute('href')).toBe(site.path);
    expect(link.getAttribute('target')).toBeNull();
    if ('brand' in site) {
      expect(marker).not.toBeNull();
      expect(link.contains(marker)).toBe(true);
      fireEvent.click(marker!);
      expect(onCollapse).not.toHaveBeenCalled();
      fireEvent.click(link);
      expect(onCollapse).not.toHaveBeenCalled();
    } else {
      expect(marker).toBeNull();
      fireEvent.click(link);
      expect(onCollapse).toHaveBeenCalledOnce();
    }
    view.unmount();
  }
});
