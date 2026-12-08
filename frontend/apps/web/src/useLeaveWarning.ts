import {useEffect, useRef} from 'react';

// 离开页面（刷新 / 关闭标签）前的浏览器确认；只注册一次监听，每次触发时读取最新的判断函数。
export function useLeaveWarning(shouldWarn: () => boolean) {
  const shouldWarnRef = useRef(shouldWarn);
  shouldWarnRef.current = shouldWarn;
  useEffect(() => {
    const warn = (event: BeforeUnloadEvent) => {if (shouldWarnRef.current()) {event.preventDefault(); event.returnValue = '';}};
    window.addEventListener('beforeunload', warn);
    return () => window.removeEventListener('beforeunload', warn);
  }, []);
}
