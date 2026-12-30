'use client';

import { type ReactNode, useId, useState } from 'react';
import { cn } from '@neuroquant/ui';

/**
 * Tabs Component
 *
 * Reusable tab navigation component with accessible ARIA roles,
 * keyboard arrow-key navigation, and theme-aware design tokens.
 */

interface TabItem {
  id: string;
  label: string;
  icon?: string;
  content: ReactNode;
}

interface TabsProps {
  items: TabItem[];
  defaultTabId?: string;
  onTabChange?: (tabId: string) => void;
}

const Tabs = ({
  items,
  defaultTabId,
  onTabChange,
}: TabsProps): JSX.Element => {
  const baseId = useId();
  const [activeTab, setActiveTab] = useState(defaultTabId || items[0]?.id || '');

  const handleTabChange = (tabId: string) => {
    setActiveTab(tabId);
    onTabChange?.(tabId);
  };

  const handleKeyDown = (event: React.KeyboardEvent<HTMLDivElement>) => {
    if (!['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(event.key)) return;
    const buttons = Array.from(
      event.currentTarget.querySelectorAll<HTMLButtonElement>('[role="tab"]:not([disabled])')
    );
    const currentIndex = buttons.indexOf(document.activeElement as HTMLButtonElement);
    if (currentIndex === -1 || buttons.length === 0) return;

    let nextIndex = currentIndex;
    if (event.key === 'ArrowRight') nextIndex = (currentIndex + 1) % buttons.length;
    else if (event.key === 'ArrowLeft') nextIndex = (currentIndex - 1 + buttons.length) % buttons.length;
    else if (event.key === 'Home') nextIndex = 0;
    else if (event.key === 'End') nextIndex = buttons.length - 1;

    event.preventDefault();
    const nextButton = buttons[nextIndex];
    nextButton?.focus();
    nextButton?.click();
  };

  const activeTabItem = items.find((item) => item.id === activeTab);

  return (
    <div className="w-full">
      {/* Tab navigation */}
      <div
        role="tablist"
        onKeyDown={handleKeyDown}
        className="flex gap-2 overflow-x-auto border-b border-[var(--ds-border-subtle)]"
      >
        {items.map((item) => {
          const isActive = item.id === activeTab;

          return (
            <button
              key={item.id}
              type="button"
              role="tab"
              id={`${baseId}-tab-${item.id}`}
              aria-selected={isActive}
              aria-controls={`${baseId}-panel-${item.id}`}
              tabIndex={isActive ? 0 : -1}
              onClick={() => handleTabChange(item.id)}
              className={cn(
                'flex items-center gap-2 whitespace-nowrap border-b-2 px-4 py-3 text-sm font-semibold transition-colors duration-150 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-[var(--ds-color-primary-300)]',
                isActive
                  ? 'border-[var(--ds-color-primary-300)] text-[var(--ds-color-primary-300)]'
                  : 'border-transparent text-[var(--ds-text-secondary)] hover:border-[var(--ds-border-strong)] hover:text-[var(--ds-text-primary)]'
              )}
            >
              {item.icon && <span aria-hidden="true" className="text-base">{item.icon}</span>}
              {item.label}
            </button>
          );
        })}
      </div>

      {/* Tab content */}
      {activeTabItem ? (
        <div
          role="tabpanel"
          id={`${baseId}-panel-${activeTabItem.id}`}
          aria-labelledby={`${baseId}-tab-${activeTabItem.id}`}
          tabIndex={0}
          className="pt-6 ds-view-transition focus-visible:outline-none"
        >
          {activeTabItem.content}
        </div>
      ) : null}
    </div>
  );
};

export default Tabs;
