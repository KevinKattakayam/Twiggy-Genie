/* Location is requested only after an explicit click. This helper never
   contacts a weather service; submission and consent remain separate. */
(function (root, factory) {
  if (typeof module === 'object' && module.exports) module.exports = factory();
  else root.twiggyContextLocation = factory();
})(typeof globalThis === 'object' ? globalThis : this, function () {
  function approximate(geolocation) {
    return new Promise((resolve,reject) => {
      if (!geolocation || typeof geolocation.getCurrentPosition !== 'function') { reject(Error('Location unavailable.')); return; }
      try {
        geolocation.getCurrentPosition(position => {
          const latitude=position?.coords?.latitude, longitude=position?.coords?.longitude;
          if (!Number.isFinite(latitude) || !Number.isFinite(longitude) ||
              latitude < -90 || latitude > 90 || longitude < -180 || longitude > 180) {
            reject(Error('Location unavailable.')); return;
          }
          resolve({latitude:Math.round(latitude*100)/100,longitude:Math.round(longitude*100)/100});
        }, () => reject(Error('Location unavailable.')),
        {enableHighAccuracy:false,timeout:10000,maximumAge:300000});
      } catch (_) { reject(Error('Location unavailable.')); }
    });
  }
  // The browser supplies a location-specific IANA zone without disclosing coordinates.
  // An empty result leaves the field editable when the browser cannot determine it.
  function localTimezone(intl) {
    try {
      const value=intl?.DateTimeFormat?.().resolvedOptions().timeZone;
      return typeof value === 'string' && value.length <= 80 ? value : '';
    } catch (_) { return ''; }
  }
  return {approximate, localTimezone};
});
