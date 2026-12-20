import React from 'react';
import { metrics, Section, useReport } from './shared.jsx';
import './member-report.css';

const columns = Object.entries({ ...metrics, net: '结余' });

export function MemberReport() {
  const { data, hidden, money, open } = useReport();
  const members = Object.entries(data.members);
  return <Section title="成员分摊" action={<small>仅统计本人账户的流水</small>}>
    {!members.length ? <p className="ls-note">本期暂无成员数据。</p> :
      <table className="ls-member-report" aria-label="成员收支与结余">
        <thead><tr>
          <th scope="col">成员</th>
          {columns.map(([basis, label]) => <th key={basis} scope="col">{label}</th>)}
        </tr></thead>
        <tbody>{members.map(([id, member], index) => {
          const name = hidden ? '成员 ' + (index + 1) :
            id === 'untagged' ? '未标注' : id === 'unassigned' ? '未分配' : id;
          return <tr key={id}>
            <th scope="row">{name}</th>
            {columns.map(([basis, label]) => {
              const value = money(member[basis] == null ? null : member[basis] / 100);
              return <td key={basis}>
                <button type="button" data-flow={basis} data-label={label}
                  aria-label={'查看' + name + label + '流水'} aria-description={value}
                  onClick={() => open({ member: id, basis })}>{value}</button>
              </td>;
            })}
          </tr>;
        })}</tbody>
      </table>}
  </Section>;
}
