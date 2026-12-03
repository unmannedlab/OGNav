# Lidar you can download by hand

OGNav downloads lidar automatically from the sources listed in the
[README](../README.md#data-sources). The agencies below also publish lidar,
but their portals need a browser, a free account, an API key, an order form
or a map selection, so OGNav cannot fetch from them for you.

To use one of them:

1. Open the portal, find your area and download the point cloud tiles
   (LAS or LAZ). If a portal offers only elevation rasters (DTM/DSM), those
   will not work: OGNav needs the point cloud.
2. Give the files to OGNav. The area is taken from the files, or you can set
   it yourself:

   ```bash
   ognav --lidar tiles/*.laz --out site
   ognav --lat 59.33 --lon 18.06 --extent 1000 --lidar tiles/*.laz --out site
   ```

   If the files carry no coordinate system (some older national deliveries
   don't), pass it with `--lidar-epsg`, for example `--lidar-epsg 25832`.

Links were checked in December 2026. Portals change: if one has moved,
search for the agency name. "Account" means a free registration unless
stated otherwise.

## Europe

| Country / region | Portal | Notes |
|---|---|---|
| Denmark | [Datafordeler: Danmarks Højdemodel](https://datafordeler.dk/dataoversigt/danmarks-hoejdemodel-dhm/) · [Dataforsyningen](https://dataforsyningen.dk/) | National point cloud (LAZ), open data. Download needs an account (the API needs a token). |
| Finland | [NLS file service: laser scanning data](https://asiointi.maanmittauslaitos.fi/karttapaikka/tiedostopalvelu/laserkeilausaineisto) · [product description](https://www.maanmittauslaitos.fi/en/maps-and-spatial-data/datasets-and-interfaces/product-descriptions/laser-scanning-data-5-p) | National LAZ, CC BY 4.0. Pick map sheets in the browser; the API needs a free key. |
| Norway | [Høydedata: LaserInnsyn](https://hoydedata.no/LaserInnsyn2/) | Most projects are open LAZ; some are restricted. Export by drawing an area. |
| Sweden | [Lantmäteriet: Laserdata Nedladdning NH](https://www.lantmateriet.se/sv/geodata/vara-produkter/produktlista/laserdata-nedladdning-nh/) · [Geotorget](https://geotorget.lantmateriet.se/) | National LAZ, open data. Needs a Geotorget account. |
| Spain | [CNIG Centro de Descargas](https://centrodedescargas.cnig.es/CentroDescargas/index.jsp) · [PNOA-LiDAR](https://pnoa.ign.es/pnoa-lidar) | National PNOA-LiDAR point clouds (LAZ), CC BY 4.0. Guests can download a limited number of files; an account lifts the limit. |
| Spain, Catalonia | [ICGC Territorial LiDAR](https://www.icgc.cat/en/Geoinformation-and-Maps/Data-and-products/Elevations/Territorial-elevations/Territorial-LiDAR) | LAZ (LAS 1.4), CC BY 4.0, through the ICGC download viewer. |
| Estonia | [Maa-amet: download elevation data](https://geoportaal.maaamet.ee/eng/spatial-data/elevation-data/download-elevation-data-p664.html) | Nationwide 1 km LAZ tiles, open licence. Choose tiles by 1:2000 map sheet number. |
| Latvia | [LGIA](https://www.lgia.gov.lv/en/) | National lidar LAS, open data, through the LGIA map browser. |
| Slovenia | [ARSO lidar (eVode)](https://gis.arso.gov.si/evode/) · [e-prostor](https://www.e-prostor.gov.si/) | National 1 km LAZ tiles (2014-2015), open. The ARSO lidar server answered "503 unavailable" when checked; try again later. |
| Slovakia | [ZBGIS: ALS products](https://www.skgeodesy.sk/geoportal-en/zbgis/als/provision-als-products) | Classified point cloud: up to 2-4 km² per download in the MAPKA app; larger areas by order form. |
| Czech Republic | [ČÚZK Geoportal](https://geoportal.cuzk.cz/) | National lidar; point clouds are mostly by order (some products are paid). |
| Belgium, Wallonia | [Géoportail de la Wallonie: lidar](https://geoportail.wallonie.be/catalogue/cd7578ef-c726-46cb-a29e-a90b3d4cd368.html) | Regional lidar; download from the catalogue record. |
| Ireland | [data.gov.ie: Open Topographic LiDAR Data](https://data.gov.ie/dataset/open-topographic-lidar-data) | Geological Survey Ireland surveys, open. Coverage is partial (coasts, towns, rivers). |
| Northern Ireland | [OpenDataNI: lidar datasets](https://admin.opendatani.gov.uk/dataset?q=Lidar) | Open datasets; check each one for point clouds vs rasters. |
| Wales | [DataMapWales lidar viewer](https://datamap.gov.wales/maps/lidar-viewer/) | Welsh Government lidar; download from the viewer. |
| Austria | [data.gv.at](https://www.data.gv.at/) · [Tirol laser data](https://www.tirol.gv.at/sicherheit/geoinformation/geodaten-tiris/laserscandaten/) | Organised by state; terms and formats differ (Tirol and others publish open data, some states sell point clouds). |
| Italy | [Geoportale Nazionale (PCN)](http://www.pcn.minambiente.it/viewer/) | Ministry of Environment lidar (mostly coasts and rivers); point clouds on request. Regions (e.g. Trentino, Alto Adige, Sardinia) publish their own. |
| Portugal | [DGT Centro de Dados](https://cdd.dgterritorio.gov.pt/) | National lidar from DGT; needs an account. |
| Germany, Bavaria | [OpenData Bayern: Laserdaten](https://geodaten.bayern.de/opengeodata/OpenDataDetail.html?pn=laserdaten) | Open LAZ (CC BY 4.0), 1 km tiles per municipality; small areas as zip, large areas through a Metalink (.meta4) list. |
| Germany, Thuringia | [Geoportal Thüringen: height data](https://www.geoportal-th.de/de-de/Downloadbereiche/Download-Offene-Geodaten-Th%C3%BCringen/Download-H%C3%B6hendaten) | Open LAZ, 1 km tiles (DL-DE Zero 2.0). Its ATOM download feed was offline when checked. |
| Germany, Saxony | [Geodaten Sachsen: height models](https://www.geodaten.sachsen.de/downloadbereich-digitale-hoehenmodelle-4851.html) | Open LAZ, 2 km tiles (DL-DE Zero 2.0). |
| Germany, Saxony-Anhalt | [Geodatenportal Sachsen-Anhalt: Open Data](https://www.geodatenportal.sachsen-anhalt.de/gfds/de/gdp-open-data.html) | Open LAZ with RGB since 2023 (DL-DE Zero 2.0). |
| Germany, Berlin | [Berlin: lidar point data](https://www.stadtentwicklung.berlin.de/geoinformation/landesvermessung/atkis/de/dom.shtml) | Open point cloud of the 2021 flight (DL-DE BY 2.0). |
| Germany, Hesse | [HVBG: airborne laser scanning](https://hvbg.hessen.de/landesvermessung/geotopographie/3d-daten/airborne-laserscanning) | Point cloud orderable online up to 1 km² free; larger areas charged. |
| Germany, Baden-Württemberg | [LGL Open GeoData](https://www.lgl-bw.de/Produkte/Open-Data/) | Check the laser scan products there; historically sold per km². |
| Germany, Lower Saxony | [LGLN 3D Geobasisdaten](https://www.lgln.niedersachsen.de/startseite/geodaten_karten/3d_geobasisdaten/) · [OpenGeoData](https://opengeodata.lgln.niedersachsen.de/) | Point cloud historically sold per km²; check OpenGeoData for current terms. |
| Germany, Mecklenburg-Vorpommern | [Geoportal MV](https://www.geoportal-mv.de/portal/) | Point cloud by application, charged. |

North Rhine-Westphalia, Brandenburg, France, Switzerland, the Netherlands,
Luxembourg, Flanders, Poland, England and Scotland are downloaded
automatically.

## Asia and Oceania

| Country / region | Portal | Notes |
|---|---|---|
| Japan, Shizuoka | [G-Spatial Information Center: VIRTUAL SHIZUOKA](https://www.geospatial.jp/ckan/dataset/virtual-shizuoka-mw) | Prefectural point clouds, CC BY 4.0, per map sheet (LAS, zip/7z, often several hundred MB). Other prefectures are downloaded automatically from AWS. |
| Hong Kong | [CEDD Spatial Data Portal: LiDAR](https://www.ginfo.cedd.gov.hk/GEOOpenData/eng/LIDAR.aspx) | 2010 and 2020 territory-wide surveys; requested through the portal. |
| Philippines | [LiPAD (DREAM / Phil-LiDAR)](https://lipad.dream.upd.edu.ph/) | Lidar for river basins and coasts; needs an account and an approved request. |
| Australia | [ELVIS (Geoscience Australia)](https://elevation.fsdf.org.au/) | National catalogue of state and federal lidar (LAZ). Select an area; the download link is emailed (name, email and CAPTCHA required). Recent Queensland data may be paid. |
| New Zealand | [LINZ Data Service](https://data.linz.govt.nz/) | Most LINZ point clouds are also on OpenTopography and download automatically; LINZ has the newest releases first. |

China, India, South Korea, Taiwan and Singapore had no open national point
clouds when checked.

## Americas

| Country / region | Portal | Notes |
|---|---|---|
| Mexico | [INEGI: relieve continental](https://www.inegi.org.mx/temas/relieve/continental/) | INEGI lidar point clouds and elevation models, free, per map sheet. |
| Canada, British Columbia | LidarBC (search "LidarBC") | Provincial lidar, open. Its portal did not answer when checked; much BC data is also in CanElevation, which downloads automatically. |
| Canada, Ontario | [Ontario GeoHub](https://geohub.lio.gov.on.ca/) | Ontario Classified Point Cloud, open. |
| Canada, Quebec | [Forêt ouverte](https://www.foretouverte.gouv.qc.ca/) | Provincial forest lidar, open. |

The United States (USGS 3DEP, TxGIO, NOAA coastal), the rest of Canada
(CanElevation) and São Paulo city are downloaded automatically.

## Terms

Each dataset keeps its own licence, usually an open licence that requires
attribution (CC BY 4.0, OGL, DL-DE). Check the portal before you redistribute
the data or results derived from it.
