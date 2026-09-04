# News word-cloud stopword sources

The word-cloud service bundles the following upstream stopword snapshots for
offline use.  The source files are kept unchanged except for their filenames;
the application normalizes entries when loading them.

## Chinese

- Source: https://github.com/stopwords-iso/stopwords-zh/blob/0f62ec9b9061b9142ed87fa6b39d386945c7cf47/stopwords-zh.txt
- Upstream commit: `0f62ec9b9061b9142ed87fa6b39d386945c7cf47`
- SHA-256 (`zh.txt`): `ea00e03f336743f6736d3e27f46a2e2c50089029229da85ec3c0192156187232`
- License: MIT (copyright Gene Diaz, 2016); see `LICENSE-zh.txt`.

## English

- Source: https://github.com/stopwords-iso/stopwords-en/blob/ccc8898188850d8fb019d5f69c14a6635c3bd115/stopwords-en.txt
- Upstream commit: `ccc8898188850d8fb019d5f69c14a6635c3bd115`
- SHA-256 (`en.txt`): `883fc88a14aa980677c80d485e6c16863fa40ff87743b1f46c6970845ed8f0a5`
- License: MIT (copyright Gene Diaz, 2016); see `LICENSE-en.txt`.

The bundled license files are identical to the upstream MIT license text and
must remain with the corresponding lists in source and desktop distributions.

## Country and area names

The country/area stopword snapshots contain the 249 ISO 3166-1 entries from
the multilingual `umpirsky/country-list` project.  They are stored as one
canonical name per line so the application can mask both single-word and
multi-word country names before tokenization.

- Source (English): https://github.com/umpirsky/country-list/blob/bd490a163ae4709bbe4b54c4f638f24e032828d2/data/en/country.csv
- Source (Simplified Chinese): https://github.com/umpirsky/country-list/blob/bd490a163ae4709bbe4b54c4f638f24e032828d2/data/zh_CN/country.csv
- Upstream commit: `bd490a163ae4709bbe4b54c4f638f24e032828d2`
- SHA-256 (`countries_en.txt`): `ab6ca257ab3542c015ec5596351204e3f19f528dee5d7071d3b9d9fc4420a1ff`
- SHA-256 (`countries_zh.txt`): `218c821541adc9a62d542f45507b1b838d0f45fd51fa9ef7be87ad7de2b023bc`
- License: MIT (copyright Saša Stamenković); see `LICENSE-country-list.txt`.
