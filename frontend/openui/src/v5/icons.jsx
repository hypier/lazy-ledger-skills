import React from 'react';
import {
  ArrowBendUpLeft, ArrowDownRight, ArrowUpRight, ArrowsCounterClockwise, ArrowsLeftRight,
  Bank, BookOpen, CalendarBlank, CalendarCheck, CaretDown, CaretLeft, CaretRight, ChartBar, ChartLineUp,
  ChartPieSlice, Check, ClockCounterClockwise, CreditCard, DotsThree, Eye, EyeSlash,
  FileArrowUp, FileText, ListChecks, MagnifyingGlass, PencilSimple, Plus, Receipt,
  SlidersHorizontal, SquaresFour, Users, Wallet, WaveSine, X,
} from '@phosphor-icons/react';

const icons = {
  overview: SquaresFour, entries: Receipt, accounts: Wallet, budget: ChartPieSlice, stats: ChartLineUp, more: DotsThree,
  prev: CaretLeft, left: CaretLeft, next: CaretRight, right: CaretRight, arrow: CaretRight, down: CaretDown,
  eye: Eye, hidden: EyeSlash, calendar: CalendarBlank, plus: Plus, refresh: ArrowsCounterClockwise, close: X,
  income: ArrowUpRight, expense: ArrowDownRight, transfer: ArrowsLeftRight, refund: ArrowBendUpLeft,
  balance_adjustment: SlidersHorizontal, filter: SlidersHorizontal, search: MagnifyingGlass, edit: PencilSimple,
  check: Check, wallet: Wallet, card: CreditCard, bank: Bank, reconcile: ListChecks,
  account: Wallet, files: FileArrowUp, group: Users, book: BookOpen, report: FileText,
  chart: ChartLineUp, month: CalendarCheck, undo: ClockCounterClockwise,
  curve: WaveSine, bar: ChartBar,
};

export function Icon({ name }) {
  const Glyph = Object.hasOwn(icons, name) ? icons[name] : Receipt;
  return <Glyph aria-hidden="true" size={20} />;
}
