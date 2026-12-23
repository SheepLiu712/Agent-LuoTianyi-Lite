module.exports = ({config}) => {
  const variant = process.env.LITE_VARIANT;
  if (variant === 'probe') {
    config.name = '天依 Lite · 技术验证';
    config.android.package = 'com.sheepliu712.agentluolite.' + variant;
  }
  return config;
};
