import React from 'react';

const paths = {
  bell: 'M4 17h16l-1.5-3.5L18 9a6 6 0 0 0-12 0l-.5 4.5L4 17ZM9.5 20a3 3 0 0 0 5 0',
  pulse: 'M2 12h5l3-8 4 16 3-8h5',
  month: 'M5 5h14q2 0 2 2v12q0 2-2 2H5q-2 0-2-2V7q0-2 2-2ZM3 10h18M8 3v4m8-4v4M7 16l3 2 6-5',
  files: 'M6 2h9l5 5v13a1 1 0 0 1-1 1H6a1 1 0 0 1-1-1V3a1 1 0 0 1 1-1Zm8 0v6h6M9 12h7m-7 4h5',
  search: 'M17 17l4 4M3 10.5a7.5 7.5 0 1 1 15 0 7.5 7.5 0 1 1-15 0Z',
  group: 'M2 6q0-2 2-2h5l3 3h8q2 0 2 2v9q0 2-2 2H4q-2 0-2-2ZM2 10h20M9 15h6m-3-3v6',
  book: 'M4 4h16v16H4ZM8 4v16m3-11h6m-6 4h4',
  account: 'M21 7H5a2 2 0 0 1 0-4h12v4M3 5v13a2 2 0 0 0 2 2h16V7m0 5h-6v4h6',
  arrow: 'm9 5 7 7-7 7', back: 'm15 5-7 7 7 7', close: 'M5 5l14 14M5 19 19 5',
  chart: 'M4 3v17h17M8 15l4-5 4 2 5-7',
};
export function Icon({ name }) {
  return <svg aria-hidden="true" width="22" height="22" fill="none" stroke="currentColor" strokeWidth="1.65"
    strokeLinecap="round" strokeLinejoin="round" viewBox="0 0 24 24"><path d={paths[name]} /></svg>;
}
