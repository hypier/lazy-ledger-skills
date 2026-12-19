import React from 'react';

const eye = 'M2 12Q12 -3 22 12Q12 27 2 12ZM15.5 12a3.5 3.5 0 1 1-7 0 3.5 3.5 0 1 1 7 0';
const paths = {
  eye, hidden: eye + 'M3 3l18 18',
  plus: 'M12 4v16M4 12h16',
  close: 'M5 5l14 14M5 19 19 5',
  arrow: 'M9 5l7 7-7 7',
  check: 'M5 4h14v16H5zM8 12l3 3 5-6',
  card: 'M3 5h18v14H3zM3 9h18M6 15h4',
  wallet: 'M3 8h18v12H3V5l14-2v5m4 4h-6v4h6',
  bank: 'M2 9h20L12 3zM5 12v6m7-6v6m7-6v6M3 21h18',
  edit: 'M4 16 17 3l4 4-13 13-5 1zM14 6l4 4',
};

export function Icon({ name }) {
  return <svg aria-hidden="true" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.65"
    strokeLinejoin="round" strokeLinecap="round"><path d={paths[name]} /></svg>;
}
