import { theme } from 'antd';
import type { ThemeConfig } from 'antd';

export type WorkspaceMode = 'light' | 'dark';
type WorkspacePalette = WorkspaceMode | 'motion';

const palettes = {
  light: {
    canvas: '#ffffff', paper: '#ffffff', navigation: '#f7f7f7',
    ink: '#181818', muted: '#626262', brand: '#202020', 'on-brand': '#ffffff',
    'brand-hover': '#393939', 'brand-soft': '#e8e8e8', accent: '#e8e8e8',
    subtle: '#f6f6f6', hover: '#ededed', border: '#dedede', 'control-border': '#bdbdbd',
    focus: '#414141', disabled: '#737373', 'disabled-bg': '#eeeeee', danger: '#ad3535',
    shadow: '0 8px 30px rgb(0 0 0 / 10%)', overlay: 'rgb(0 0 0 / 32%)',
  },
  dark: {
    canvas: '#121212', paper: '#1b1b1b', navigation: '#171717',
    ink: '#f2f2f2', muted: '#adadad', brand: '#f2f2f2', 'on-brand': '#171717',
    'brand-hover': '#bdbdbd', 'brand-soft': '#323232', accent: '#323232',
    subtle: '#232323', hover: '#2a2a2a', border: '#373737', 'control-border': '#626262',
    focus: '#d6d6d6', disabled: '#909090', 'disabled-bg': '#2a2a2a', danger: '#ff9b9b',
    shadow: '0 10px 32px rgb(0 0 0 / 36%)', overlay: 'rgb(0 0 0 / 60%)',
  },
  motion: {
    canvas: '#101117', paper: '#181a22', navigation: '#14151c',
    ink: '#f0f0f5', muted: '#b0b2c2', brand: '#edbe78', 'on-brand': '#271b0d',
    'brand-hover': '#f6d49e', 'brand-soft': '#332b21', accent: '#373044',
    subtle: '#1e202a', hover: '#282b37', border: '#333643', 'control-border': '#656a7a',
    focus: '#b1a6ff', disabled: '#a2a4b3', 'disabled-bg': '#292b35', danger: '#ffa6a2',
    shadow: '0 12px 34px rgb(0 0 0 / 32%)', overlay: 'rgb(7 8 14 / 67%)',
  },
};

export const workspaceFont = 'Inter, -apple-system, BlinkMacSystemFont, "PingFang SC", "Microsoft YaHei", sans-serif';

// Ant Design dims the primary seed in dark mode. Match the native controls
// while keeping its dark status colors and popup surfaces.
const darkAlgorithm: typeof theme.darkAlgorithm = (seed, mapped) => ({
  ...theme.darkAlgorithm(seed, mapped),
  colorPrimary: seed.colorPrimary,
});

export function applyWorkspacePalette(root: HTMLElement, palette: WorkspacePalette) {
  const scheme = palette === 'light' ? 'light' : 'dark';
  root.dataset.theme = scheme;
  if (palette === 'motion') root.dataset.workspaceSkin = 'motion';
  else delete root.dataset.workspaceSkin;
  root.dataset.workspaceLayout = 'quiet';
  root.style.colorScheme = scheme;
  for (const [name, value] of Object.entries(palettes[palette])) {
    root.style.setProperty('--zh-' + name, value);
  }
  root.style.setProperty('--zh-font', workspaceFont);
}

function makeWorkspaceTheme(palette: WorkspacePalette): ThemeConfig {
  const p = palettes[palette];
  const dark = palette !== 'light';
  return {
    algorithm: dark ? darkAlgorithm : theme.defaultAlgorithm,
    token: {
      colorPrimary: p.brand, colorPrimaryHover: p['brand-hover'], colorPrimaryActive: p.ink,
      colorPrimaryBg: p['brand-soft'], colorPrimaryBgHover: p.hover,
      colorPrimaryBorder: p['control-border'], colorPrimaryBorderHover: p.focus,
      colorPrimaryText: p.ink, colorPrimaryTextHover: p['brand-hover'], colorPrimaryTextActive: p.ink,
      colorLink: p.ink, colorLinkHover: p['brand-hover'], colorLinkActive: p.ink,
      colorTextBase: p.ink, colorText: p.ink, colorTextSecondary: p.muted,
      colorTextDescription: p.muted, colorTextPlaceholder: p.muted,
      colorTextDisabled: p.disabled, colorTextLightSolid: p['on-brand'],
      colorBgBase: p.canvas, colorBgLayout: p.canvas, colorBgContainer: p.paper,
      colorBgContainerDisabled: p['disabled-bg'], colorBgElevated: p.paper, colorBgMask: p.overlay,
      colorBgSpotlight: p.brand,
      colorBorder: p['control-border'], colorBorderSecondary: p.border, colorSplit: p.border,
      colorFillAlter: p.subtle, controlItemBgHover: p.hover,
      controlItemBgActive: p['brand-soft'], controlItemBgActiveHover: p.hover,
      controlOutline: p.focus, boxShadowSecondary: p.shadow,
      colorSuccess: dark ? '#86c8a8' : '#286748',
      colorWarning: dark ? '#e3bb77' : '#845b16',
      colorError: p.danger, colorInfo: dark ? '#a6bfe2' : '#476889',
      fontFamily: workspaceFont, fontFamilyCode: 'ui-monospace, SFMono-Regular, Menlo, Consolas, monospace',
      fontSize: 14, borderRadius: 8, borderRadiusLG: 14, borderRadiusSM: 6,
      controlHeight: 38, controlHeightLG: 46, controlHeightSM: 30,
    },
    components: {
      Button: {
        fontWeight: 560, iconGap: 7, paddingInline: 15, paddingInlineSM: 10,
        contentFontSize: 14, contentFontSizeSM: 13, contentFontSizeLG: 15,
        primaryColor: p['on-brand'], primaryShadow: 'none', defaultShadow: 'none', dangerShadow: 'none',
        defaultColor: p.ink, defaultBg: p.paper, defaultBorderColor: p['control-border'],
        defaultHoverColor: p.ink, defaultHoverBg: p.hover, defaultHoverBorderColor: p.focus,
        defaultActiveColor: p.ink, defaultActiveBg: p['brand-soft'], defaultActiveBorderColor: p.focus,
      },
      Card: { headerFontSize: 16, headerFontSizeSM: 14, headerHeight: 54, headerHeightSM: 42 },
      Table: {
        headerBg: p.subtle, headerColor: p.ink, headerSplitColor: p.border, borderColor: p.border,
        rowHoverBg: p.hover, rowSelectedBg: p['brand-soft'], cellFontSizeSM: 13,
        cellPaddingBlockSM: 9, cellPaddingInlineSM: 12,
      },
      Tabs: {
        inkBarColor: p.brand, itemColor: p.muted, itemSelectedColor: p.ink,
        itemHoverColor: p.ink, horizontalItemGutter: 24,
      },
      Tag: { defaultBg: p.subtle, defaultColor: p.ink },
    },
  };
}

export const workspaceThemes = {
  light: makeWorkspaceTheme('light'),
  dark: makeWorkspaceTheme('dark'),
  motion: makeWorkspaceTheme('motion'),
};
