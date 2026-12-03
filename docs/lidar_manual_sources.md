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
| Denmark | [Datafordeler: Danmarks Højdemodel](https://datafordeler.dk/dataoversigt/danmarks-hoejdemodel-dhm/) · [Dataforsyningen](https://dataforsyningen.dk/) | The 2018-2022 national point cloud downloads automatically (Flai mirror). Newer releases need a Datafordeler account (the API needs a token). |
| Finland | [NLS file service: laser scanning data](https://asiointi.maanmittauslaitos.fi/karttapaikka/tiedostopalvelu/laserkeilausaineisto) · [product description](https://www.maanmittauslaitos.fi/en/maps-and-spatial-data/datasets-and-interfaces/product-descriptions/laser-scanning-data-5-p) | The 0.5 pts/m² national data (2008-2023) downloads automatically (Flai mirror). The denser 5 pts/m² product is from the NLS file service (CC BY 4.0; the API needs a free key). |
| Norway | [Høydedata: LaserInnsyn](https://hoydedata.no/LaserInnsyn2/) | Most projects are open LAZ; some are restricted. Export by drawing an area. |
| Sweden | [Lantmäteriet: Laserdata Nedladdning NH](https://www.lantmateriet.se/sv/geodata/vara-produkter/produktlista/laserdata-nedladdning-nh/) · [Geotorget](https://geotorget.lantmateriet.se/) | National LAZ, open data. Needs a Geotorget account. |
| Spain | [CNIG Centro de Descargas](https://centrodedescargas.cnig.es/CentroDescargas/index.jsp) · [PNOA-LiDAR](https://pnoa.ign.es/pnoa-lidar) | PNOA-LiDAR coverages 1 and 2 (2008-2021) and the Canary Islands download automatically (Flai mirror). The newer third coverage is on CNIG (CC BY 4.0): guests can download a limited number of files; an account lifts the limit. |
| Spain, Catalonia | [ICGC Territorial LiDAR](https://www.icgc.cat/en/Geoinformation-and-Maps/Data-and-products/Elevations/Territorial-elevations/Territorial-LiDAR) | LAZ (LAS 1.4), CC BY 4.0, through the ICGC download viewer. |
| Slovakia | [ZBGIS: ALS products](https://www.skgeodesy.sk/geoportal-en/zbgis/als/provision-als-products) | Classified point cloud: up to 2-4 km² per download in the MAPKA app; larger areas by order form. |
| Czech Republic | [ČÚZK Geoportal](https://geoportal.cuzk.cz/) | National lidar; point clouds are mostly by order (some products are paid). |
| Belgium, Wallonia | [Géoportail de la Wallonie: lidar](https://geoportail.wallonie.be/catalogue/cd7578ef-c726-46cb-a29e-a90b3d4cd368.html) | About half of the 2021-2022 survey downloads automatically (the Flai mirror is partial: Liège and Namur cities are missing). The full survey and older ones are on the Géoportail. |
| Ireland | [data.gov.ie: Open Topographic LiDAR Data](https://data.gov.ie/dataset/open-topographic-lidar-data) | Geological Survey Ireland surveys, open. Coverage is partial (coasts, towns, rivers). Dublin city centre (2015, NYU) downloads automatically. |
| Northern Ireland | [OpenDataNI: lidar datasets](https://admin.opendatani.gov.uk/dataset?q=Lidar) | Open datasets; check each one for point clouds vs rasters. |
| Wales | [DataMapWales lidar viewer](https://datamap.gov.wales/maps/lidar-viewer/) | Welsh Government lidar; download from the viewer. |
| Austria | [data.gv.at](https://www.data.gv.at/) · [Tirol laser data](https://www.tirol.gv.at/sicherheit/geoinformation/geodaten-tiris/laserscandaten/) | Organised by state; terms and formats differ (Tirol and others publish open data, some states sell point clouds). |
| Italy | [Geoportale Nazionale (PCN)](http://www.pcn.minambiente.it/viewer/) | Ministry of Environment lidar (mostly coasts and rivers); point clouds on request. Regions (e.g. Trentino, Alto Adige, Sardinia) publish their own. |
| Portugal | [DGT Centro de Dados](https://cdd.dgterritorio.gov.pt/) | National lidar from DGT; needs an account. |
| Germany, Thuringia | [Geoportal Thüringen: height data](https://www.geoportal-th.de/de-de/Downloadbereiche/Download-Offene-Geodaten-Th%C3%BCringen/Download-H%C3%B6hendaten) | Open LAZ, 1 km tiles (DL-DE Zero 2.0). Its download server showed an outage page when checked (December 2026), so OGNav does not fetch it yet. |
| Germany, Saxony-Anhalt | [Geodatenportal Sachsen-Anhalt: Open Data](https://www.geodatenportal.sachsen-anhalt.de/gfds/de/gdp-open-data.html) | Open LAZ with RGB since 2023 (DL-DE Zero 2.0). |
| Germany, Rhineland-Palatinate | [LVermGeo: Laserpunkte](https://lvermgeo.rlp.de/fileadmin/lvermgeo/pdf/produktblaetter/Laserpunkte.pdf) · [GeoShop RLP](https://geoshop.rlp.de/) | Laser points are a fee-based product (free for science on request); terrain models are open. |
| Germany, Schleswig-Holstein, Hamburg, Bremen, Saarland | State survey offices | Terrain models are open; raw point clouds were not found as open downloads when checked. |
| Germany, Hesse | [HVBG: airborne laser scanning](https://hvbg.hessen.de/landesvermessung/geotopographie/3d-daten/airborne-laserscanning) · [Geodaten-Shop](https://gds.hessen.de/) · [open data terms](https://hvbg.hessen.de/open-data) | Point cloud free of charge (open data), but only by ordering in the shop; there is no download centre for it. |
| Germany, Baden-Württemberg | [LGL Open GeoData](https://www.lgl-bw.de/Produkte/Open-Data/) | Point clouds (ALS) are sold per km² (LAS/LAZ); order from LGL. Derived terrain and surface models are open. |
| Germany, Lower Saxony | [LGLN 3D Geobasisdaten](https://www.lgln.niedersachsen.de/startseite/geodaten_karten/3d_geobasisdaten/) · [OpenGeoData.NI](https://ni-lgln-opengeodata.hub.arcgis.com/) | Classified point cloud in 1 km LAZ tiles; check OpenGeoData.NI for the current open releases. |
| Germany, Mecklenburg-Vorpommern | [Geoportal MV](https://www.geoportal-mv.de/portal/) · [ALS ATOM feed](https://www.geodaten-mv.de/dienste/als_atom) | 1 km LAZ tiles listed in the ATOM feed, but each download needs a login; internal use is free, external use needs a licence from LAiV-MV. |

Downloaded automatically: France, Switzerland, the Netherlands, Luxembourg,
Belgium (Flanders and Wallonia), Poland, England, Scotland, Denmark, Finland,
Estonia, Latvia, Lithuania, Slovenia, Spain, Dublin, and the German states
North Rhine-Westphalia, Brandenburg, Berlin, Bavaria and Saxony.

## Asia and Oceania

| Country / region | Portal | Notes |
|---|---|---|
| Japan, Shizuoka | [G-Spatial Information Center: VIRTUAL SHIZUOKA](https://www.geospatial.jp/ckan/dataset/virtual-shizuoka-mw) | Prefectural point clouds, CC BY 4.0, per map sheet (LAS, zip/7z, often several hundred MB). Other prefectures are downloaded automatically from AWS. |
| Japan, Ishikawa (Noto) | [Japan point clouds on AWS](https://registry.opendata.aws/japan_pointcloud/) | 2024 survey after the Noto earthquake, CC BY 4.0. Its files are named by survey block (notoeast1.zip, ...) rather than map sheet, so OGNav cannot pick tiles for an area; download the blocks you need. |
| Japan, national (GSI) | [GSI point cloud data](https://www.gsi.go.jp/gazochosa/tengun.html) · [order from the Japan Map Center](https://net.jmc.or.jp/mapdata/3d/tengun.html) | GSI's own airborne lidar (LAZ, ≥4 pts/m²), growing regional coverage. Paid (per 2nd-level mesh) and use needs a Survey Act application. |
| Hong Kong | [CEDD Spatial Data Portal: LiDAR](https://www.ginfo.cedd.gov.hk/GEOOpenData/eng/LIDAR.aspx) · [portal](https://sdportal.cedd.gov.hk/#/en/) | 2010 and 2020 territory-wide surveys, free under the DATA.GOV.HK terms, but ordered through the portal rather than downloaded directly. |
| India | [Integrated Geospatial Data-sharing Interface (GDI)](https://catalogue.geospatial.org.in/) | One aerial lidar set (Thiruvananthapuram, Kerala, 2022, ~3 x 2 km, COPC/LAS) for research; downloads need a GDI account. Other Indian elevation data there are rasters. |
| Philippines | [LiPAD (DREAM / Phil-LiDAR)](https://lipad.dream.upd.edu.ph/) | Lidar for river basins and coasts; needs an account and an approved request. |
| Australia | [ELVIS (Geoscience Australia)](https://elevation.fsdf.org.au/) | National catalogue of state and federal lidar (LAZ). Select an area; the download link is emailed (name, email and CAPTCHA required), and its API accepts requests only from the ELVIS website, so OGNav cannot use it. Recent Queensland data may be paid. Three CSIRO surveys (Fitzroy WA, Mitchell and Herbert River QLD, Norfolk Island) download automatically. |
| New Zealand | [LINZ Data Service](https://data.linz.govt.nz/) | Most LINZ point clouds are also on OpenTopography and download automatically; LINZ has the newest releases first. |

Tokyo, Kanagawa and Yamanashi (Japan) are downloaded automatically. China,
India, South Korea, Taiwan, Singapore and the rest of Asia had no open
national point clouds when checked; Taiwan's national terrain model is
classified. OpenTopography holds a few research surveys in Asia (for
example Taiwan's Central Range rivers), which are downloaded automatically.

## Africa

No African country publishes an open national lidar point cloud. The
City of Cape Town releases a 5 m terrain model derived from its 2018-2019
lidar, not the point cloud, and the few research surveys (for example
Kruger National Park rivers, 2012, on the
[CEDA archive](https://catalogue.ceda.ac.uk/uuid/a2e82c7f92dc4f389a7fb7e4e6629c9e/))
need an archive account. For areas in Africa, bring your own point cloud.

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
