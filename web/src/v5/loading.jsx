import React from 'react';

export function Loading({ children }) {
  return <div className="v5-loading" role="status">
    <span className="v5-sr">{children}</span>
    <div aria-hidden="true"><i /><i /></div>
    <div aria-hidden="true"><i /><i /><i /></div>
  </div>;
}
