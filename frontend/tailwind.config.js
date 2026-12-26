/** @type {import('tailwindcss').Config} */
export default {
  content: [
    './index.html',
    './src/**/*.{vue,js,ts,jsx,tsx}',
  ],
  theme: {
    extend: {
      colors: {
        // Obsidian Cinema — 中性黑曜石表面色阶
        cinema: {
          canvas: '#0A0B0E',
          subtle: '#0E1015',
          surface: '#13161D',
          elevated: '#1A1E28',
          active: '#222836',
        },
        // 兼容既有 space.* 类名，平滑收敛到中性黑曜石色阶
        space: {
          950: '#0A0B0E',
          900: '#0E1015',
          800: '#13161D',
          700: '#1A1E28',
        },
        // 克制强调色与语义色
        electric: '#5E8BFF',
        neon: '#34D399',
        warn: '#FBBF24',
        danger: '#F87171',
      },
      fontFamily: {
        sans: [
          '-apple-system',
          'BlinkMacSystemFont',
          '"SF Pro Text"',
          '"PingFang SC"',
          '"Hiragino Sans GB"',
          '"Segoe UI"',
          '"Microsoft YaHei"',
          'sans-serif',
        ],
        hud: [
          '"JetBrains Mono"',
          '"SF Mono"',
          '"Cascadia Code"',
          'ui-monospace',
          'Menlo',
          'Consolas',
          'monospace',
        ],
        mono: [
          '"JetBrains Mono"',
          '"SF Mono"',
          '"Cascadia Code"',
          'ui-monospace',
          'Menlo',
          'Consolas',
          'monospace',
        ],
      },
      boxShadow: {
        'cinema-card': 'inset 0 1px 0 rgba(255, 255, 255, 0.05), 0 1px 2px rgba(0, 0, 0, 0.35)',
        'cinema-elevated': 'inset 0 1px 0 rgba(255, 255, 255, 0.06), 0 8px 24px -8px rgba(0, 0, 0, 0.6)',
        'glow-blue': 'inset 0 1px 0 rgba(255, 255, 255, 0.06), 0 0 0 1px rgba(94, 139, 255, 0.28)',
        'glow-green': 'inset 0 1px 0 rgba(255, 255, 255, 0.06), 0 0 0 1px rgba(52, 211, 153, 0.26)',
        'glow-yellow': 'inset 0 1px 0 rgba(255, 255, 255, 0.06), 0 0 0 1px rgba(251, 191, 36, 0.26)',
        'glow-red': 'inset 0 1px 0 rgba(255, 255, 255, 0.06), 0 0 0 1px rgba(248, 113, 113, 0.26)',
      },
      dropShadow: {
        glow: '0 0 0 transparent',
      },
    },
  },
  plugins: [],
}
