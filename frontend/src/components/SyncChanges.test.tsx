import { render, screen } from '@testing-library/react';
import { expect, it } from 'vitest';
import { SyncChanges } from './SyncChanges';

it('区分历史邮箱、首次切换和后续企业邮箱更新', () => {
  const legacy = { email: 'work@example.test', field_readability: { email: 'readable' } };
  const current = { email: 'company@example.test', field_readability: { enterprise_email: 'readable' } };
  render(<SyncChanges changes={[
    { id: 1, after: legacy },
    { id: 2, before: legacy, after: current },
    { id: 3, before: current, after: { ...current, email: null } },
  ]} />);
  expect(screen.getByText('邮箱')).toBeTruthy();
  expect(screen.getByText('工作邮箱 → 企业邮箱')).toBeTruthy();
  expect(screen.getByText('企业邮箱')).toBeTruthy();
});
