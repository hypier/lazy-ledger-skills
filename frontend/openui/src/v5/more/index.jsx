import React, { useState } from 'react';
import { WorkbenchContext } from '../../workbench-panels.jsx';
import { LocalAnalysis } from '../../workbench-insights.jsx';
import { Action, Dialog, Feedback, Icon, Tools, formatters, issueName, useTools, useView } from './shared.jsx';
import { Coverage, EvidencePanel } from './evidence.jsx';
import { Analysis } from './analysis.jsx';
import { Inspection, Queue } from './checks.jsx';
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

function Tool({ icon, title, hint, children }) {
  const [open, setOpen] = useState(false);
  return <>
    <MenuItem {...{ icon, title, hint }} onClick={() => setOpen(true)} />
    {open && <Dialog title={title} close={() => setOpen(false)}>{children}</Dialog>}
  </>;
}

function LegacyReports() {
  const { privateMode, data } = useTools();
  if (privateMode) return <p>旧版报告会显示金额，请先关闭隐私模式。</p>;
  return <>
    <p>这些本地报告在新窗口打开，包含完整金额。打开月报会在本机生成或更新对应月份的 HTML 文件。</p>
    <div className="mt-inline">
      <a href="/" target="_blank" rel="noopener noreferrer">打开全账本报告</a>
      <a href={'/bill/' + data.monthly_report.month} target="_blank" rel="noopener noreferrer">
        生成并打开 {data.monthly_report.month} 月报
      </a>
    </div>
  </>;
}

function Menu({ checkup = false }) {
  const { data, navigate, privateMode } = useTools();
  const { month, issues, coverage } = data;
  const names = [...new Set(issues.map(issue => issueName(issue.code)))];
  const go = page => () => navigate(page, { month });
  return <>
    {!checkup && <div className="mt-feature">
      <MenuItem icon="bell" title="待核对" count={issues.length} onClick={go('review')}
        hint={names.slice(0, 2).join(' · ') || '当前范围没有待核对事项'} />
      <MenuItem icon="pulse" title="账目体检" hint="基础检查与全账本详查" onClick={go('checkup')} />
    </div>}
    <div className="mt-columns">
      <section aria-label="核对工具">
        <h2>核对工具</h2>
        {checkup && <MenuItem icon="bell" title="待核对" count={issues.length} hint="查看核对详情与处理建议" onClick={go('review')} />}
        <Tool icon="files" title="导入覆盖" hint={'账单覆盖与关联 · ' + coverage.sources.length + ' 份账单'}><Coverage /></Tool>
        <Tool icon="search" title="证据追溯" hint="按来源单号、流水编号或商户查找"><EvidencePanel /></Tool>
        <MenuItem icon="account" title="账户核对" hint="查看确认余额和核对依据" onClick={go('accounts')} />
      </section>
      <section aria-label="分析工具">
        <h2>分析工具</h2>
        <Tool icon="group" title="临时归集" hint="按行程、商户或成员归集流水"><Analysis group /></Tool>
        <Tool icon="chart" title="月度支出体检" hint="比较同期支出，查找变化原因"><Analysis /></Tool>
        {!checkup && <Tool icon="pulse" title="本机 AI 分析" hint="使用浏览器已安装的模型解读收支">
          {privateMode ? <p>请先关闭隐私模式再解读收支。</p> :
            <WorkbenchContext.Provider value={{ data }}><LocalAnalysis /></WorkbenchContext.Provider>}
        </Tool>}
      </section>
    </div>
    {!checkup && <section className="mt-reports" aria-label="报表与明细">
      <h2>报表与明细</h2>
      <div className="mt-columns">
        <MenuItem icon="month" title="月度报表" hint="查看当月收支与分类明细" onClick={go('monthly')} />
        <MenuItem icon="chart" title="收支统计" hint="查看分类、趋势和收支对比" onClick={go('stats')} />
        <Tool icon="book" title="旧版报告" hint="打开全账本报告或生成本地月报"><LegacyReports /></Tool>
        {data.work && <MenuItem icon="account" title="工作结算" hint="查看工作净所得的结算依据"
          onClick={() => navigate('entries', { month, filters: { basis: 'work' } })} />}
      </div>
    </section>}
  </>;
}

function Page({ children, back = false, ...props }) {
  const { month, refreshKey, privateMode, navigate, onChanged } = props;
  const [notice, setNotice] = useState(null);
  const view = useView(month, refreshKey);
  const { data, retry: refresh } = view;
  function changed(receipt) {
    setNotice({ month, message: '已保存流水分类。' +
      (receipt.history?.state === 'pending' ? '本地快照待重试，无需再次保存。' : '') });
    refresh();
    onChanged(receipt);
  }
  return <div className="v5-more">
    {back && <Action link onClick={() => navigate('more', { month })}><Icon name="back" />返回更多</Action>}
    {notice && notice.month === month && <p role="status" className="mt-success">{notice.message}</p>}
    <Feedback {...view} />
    {data && <Tools.Provider key={data.write_token} value={{
      ...props, data, refresh, changed, ...formatters(data, privateMode),
    }}>{children}</Tools.Provider>}
  </div>;
}

export function More(props) {
  return <Page {...props}><Menu /></Page>;
}

export function Checkup(props) {
  return <Page {...props} back><Inspection /><Menu checkup /></Page>;
}

export function Review(props) {
  return <Page {...props} back><Queue key={JSON.stringify([props.filters?.id, props.filters?.code])} /></Page>;
}
