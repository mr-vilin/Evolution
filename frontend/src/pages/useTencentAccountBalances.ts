import { useEffect, useRef, useState } from 'react';
import { request } from '../services/http';
import type { TencentAccount } from './TencentAccountsPage';

const MAX_CONCURRENT_BALANCE_REQUESTS = 4;
const EMPTY_BALANCES: ReadonlyMap<string, string | null> = new Map();

interface BalanceResponse {
  account_id: string;
  uin: string;
  amounts: { real_balance: string };
}

export function canQueryBalance(account: TencentAccount) {
  return account.is_enabled && account.verification_status === 'verified';
}

export function useTencentAccountBalances(accounts: TencentAccount[] | null, visibleAccounts: TencentAccount[]) {
  const [settled, setSettled] = useState<{
    accounts: TencentAccount[];
    values: Map<string, string | null>;
  } | null>(null);
  const pending = useRef(new Map<string, AbortController>());
  const balances = settled?.accounts === accounts ? settled.values : EMPTY_BALANCES;

  useEffect(() => {
    const requests = pending.current;
    return () => {
      for (const controller of requests.values()) controller.abort();
      requests.clear();
    };
  }, [accounts]);

  useEffect(() => {
    if (!accounts) return;
    const requests = pending.current;

    async function load(account: TencentAccount, accountList: TencentAccount[]) {
      const controller = new AbortController();
      requests.set(account.id, controller);
      const timeout = window.setTimeout(() => controller.abort(), 15000);
      let amount: string | null = null;
      try {
        const { data } = await request<BalanceResponse>(
          `/admin/api/tencent/accounts/${encodeURIComponent(account.id)}/balance`,
          { signal: controller.signal },
        );
        const balance = data?.amounts?.real_balance;
        if (!controller.signal.aborted && data?.account_id === account.id && data.uin === account.uin
            && typeof balance === 'string' && balance.trim()) {
          amount = balance;
        }
      } catch {
        // Each failed query leaves a retry in its own row.
      } finally {
        window.clearTimeout(timeout);
      }
      if (requests.get(account.id) !== controller) return;
      requests.delete(account.id);
      setSettled(previous => {
        const values = new Map(previous?.accounts === accountList ? previous.values : EMPTY_BALANCES);
        values.set(account.id, amount);
        return { accounts: accountList, values };
      });
    }

    // A balance query holds a database connection while it calls Tencent Cloud.
    for (const account of visibleAccounts) {
      if (requests.size >= MAX_CONCURRENT_BALANCE_REQUESTS) break;
      if (canQueryBalance(account) && !balances.has(account.id) && !requests.has(account.id)) {
        void load(account, accounts);
      }
    }
  }, [accounts, visibleAccounts, balances]);

  function retry(accountId: string) {
    setSettled(previous => {
      if (!previous || previous.accounts !== accounts || previous.values.get(accountId) !== null) return previous;
      const values = new Map(previous.values);
      values.delete(accountId);
      return { accounts: previous.accounts, values };
    });
  }

  return { balances, retry };
}
