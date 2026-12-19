import React from 'react';
import { Icon } from './shared.jsx';
import './more.css';

function MenuItem({ icon, title, hint, count, onClick }) {
  return <button type="button" className="mt-item" onClick={onClick} aria-label={title}
    aria-description={(count != null ? count + ' 项，' : '') + hint}>
    <span className={'mt-symbol mt-' + icon}><Icon name={icon} /></span>
    <span><strong>{title}</strong>{count != null && <span className="mt-tag">{count}</span>}
      <small>{hint}</small>
    </span>
    <Icon name="arrow" />
  </button>;
}

export function More({ open, navigate, lastDelete }) {
  return <div className="v5-more">
    <div className="mt-feature">
      <MenuItem icon="files" title="导入账单" hint="逐行核对来源、候选与控制数" onClick={() => open('import')} />
      <MenuItem icon="pulse" title="撤销操作 / 恢复" hint="用回执编号恢复已删除流水"
        onClick={() => open('undo', undefined, undefined, lastDelete)} />
    </div>
    <div className="mt-columns">
      <section aria-label="核对工具">
        <h2>核对工具</h2>
        <MenuItem icon="account" title="确认余额" hint="核对单户或组合余额" onClick={() => open('reconcile')} />
        <MenuItem icon="group" title="设置成员" hint="新增成员或更新名称" onClick={() => open('settings')} />
        <MenuItem icon="search" title="证据追溯" hint="从流水查看凭证与分配" onClick={() => navigate('entries')} />
      </section>
      <section aria-label="分析工具">
        <h2>分析工具</h2>
        <MenuItem icon="book" title="工作资金" hint="查看代管、核销及退款" onClick={() => navigate('work_funds')} />
        <MenuItem icon="chart" title="收支统计" hint="查看分类、趋势和成员" onClick={() => navigate('stats')} />
        <MenuItem icon="month" title="月度报表" hint="查看月度收支和预算" onClick={() => navigate('monthly')} />
      </section>
    </div>
  </div>;
}

export { More as Checkup, More as Review };
