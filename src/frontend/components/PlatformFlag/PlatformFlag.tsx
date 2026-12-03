// Copyright The OpenTelemetry Authors
// SPDX-License-Identifier: Apache-2.0

import * as S from './PlatformFlag.styled';

// The server reads ENV_PLATFORM, the variable _document writes into window.ENV as
// NEXT_PUBLIC_PLATFORM. Upstream read only window.ENV, so the server rendered 'local' and
// the browser 'kubernetes': React hydration error #418 (text mismatch) on every page.
const NEXT_PUBLIC_PLATFORM =
  (typeof window !== 'undefined' ? window.ENV.NEXT_PUBLIC_PLATFORM : process.env.ENV_PLATFORM) || 'local';

const platform = NEXT_PUBLIC_PLATFORM;

const PlatformFlag = () => {
  return (
    <S.Block>{platform}</S.Block>
  );
};

export default PlatformFlag;
