# ruff: noqa: E501
"""Sample supplier files in the shapes Aura Tekstil may receive."""

NESTED = """<?xml version="1.0" encoding="UTF-8"?>
<catalog>
  <products>
    <product id="P1">
      <title>Yazlık Elbise</title>
      <category>Kadın &gt; Elbise</category>
      <brand>Moda</brand>
      <description><![CDATA[<p>Hafif <b>kumaş</b></p>]]></description>
      <images><image>https://sup.example/1.jpg</image><image>https://sup.example/2.jpg</image></images>
      <gender>female</gender>
      <agegroup>adult</agegroup>
      <price currency="TRY">199.90</price>
      <variants>
        <variant sku="P1-K-M"><colour>Kırmızı</colour><size>M</size><barcode>4006381333931</barcode><stock>5</stock></variant>
        <variant sku="P1-K-L"><colour>Kırmızı</colour><size>L</size><barcode>4006381333948</barcode><stock>0</stock></variant>
      </variants>
    </product>
    <product id="P2">
      <title>Keten Gömlek</title>
      <category>Erkek &gt; Gömlek</category>
      <price currency="TRY">149.50</price>
      <variants>
        <variant sku="P2-M-M"><colour>Mavi</colour><size>M</size><stock>2</stock></variant>
      </variants>
    </product>
  </products>
</catalog>
""".encode()

FLAT = """<?xml version="1.0" encoding="UTF-8"?>
<rows>
  <row><model>E-1</model><sku>E-1-S</sku><name>Elbise</name><colour>Siyah</colour><size>S</size><price>100</price></row>
  <row><model>E-1</model><sku>E-1-M</sku><name>Elbise</name><colour>Siyah</colour><size>M</size><price>100</price></row>
  <row><model>G-2</model><sku>G-2-M</sku><name>Gömlek</name><colour>Mavi</colour><size>M</size><price>80</price></row>
</rows>
""".encode()

# A Google Merchant Center style feed: RSS 2.0 with the g: namespace.
RSS = """<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0" xmlns:g="http://base.google.com/ns/1.0">
  <channel>
    <title>Mağaza</title>
    <item><g:id>A1</g:id><title>Elbise</title><g:price>100.00 TRY</g:price><g:color>Siyah</g:color></item>
    <item><g:id>A2</g:id><title>Gömlek</title><g:price>80.00 TRY</g:price><g:color>Mavi</g:color></item>
  </channel>
</rss>
""".encode()

BILLION_LAUGHS = b"""<?xml version="1.0"?>
<!DOCTYPE lolz [
  <!ENTITY lol "lol">
  <!ENTITY lol2 "&lol;&lol;&lol;&lol;&lol;&lol;&lol;&lol;&lol;&lol;">
  <!ENTITY lol3 "&lol2;&lol2;&lol2;&lol2;&lol2;&lol2;&lol2;&lol2;&lol2;&lol2;">
]>
<catalog><product><title>&lol3;</title></product></catalog>
"""

EXTERNAL_ENTITY = b"""<?xml version="1.0"?>
<!DOCTYPE catalog [ <!ENTITY secret SYSTEM "file:///etc/passwd"> ]>
<catalog><product><title>&secret;</title></product></catalog>
"""

EXTERNAL_DTD = b"""<?xml version="1.0"?>
<!DOCTYPE catalog SYSTEM "http://evil.example/x.dtd">
<catalog><product><title>x</title></product></catalog>
"""
