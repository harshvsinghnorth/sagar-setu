/** Who the data comes from. Open-Meteo and Marine Regions ask for this in their licences. */
const SOURCES: [string, string, string][] = [
  ["Fishing zones and sea warnings", "INCOIS", "https://incois.gov.in/"],
  ["Lightning warnings", "NDMA SACHET", "https://sachet.ndma.gov.in/"],
  ["Cyclones", "GDACS", "https://www.gdacs.org/"],
  ["Airport reports", "NOAA Aviation Weather Center", "https://aviationweather.gov/"],
  ["Plankton", "NOAA CoastWatch", "https://coastwatch.noaa.gov/"],
  ["Maritime boundaries", "Marine Regions, VLIZ (CC BY 4.0)", "https://www.marineregions.org/"],
  ["Map", "OpenStreetMap contributors", "https://www.openstreetmap.org/copyright"],
];

export default function Credits() {
  return (
    <footer className="credits">
      <p>
        Weather data by <a href="https://open-meteo.com/" target="_blank" rel="noreferrer">Open-Meteo.com</a> (CC BY 4.0), sometimes
        fetched by your own browser.
        A student project, not an official service: before you sail, follow the warnings of INCOIS, the India
        Meteorological Department and the Coast Guard (1554 for rescue at sea).
      </p>
      <details>
        <summary>All data sources</summary>
        {SOURCES.map(([what, who, url], i) => (
          <span key={what}>{i > 0 && " · "}{what}: <a href={url} target="_blank" rel="noreferrer">{who}</a></span>
        ))}
      </details>
    </footer>
  );
}
