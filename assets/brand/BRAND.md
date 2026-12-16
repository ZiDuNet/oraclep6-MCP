# MCP for Primavera P6 brand assets

The supplied `image-1.svg` combines a schedule/network symbol with a vertical wordmark. The application icon crops
the symbol, preserving its navy schedule bars, cyan network and red connector. Horizontal lockups pair that symbol
with the product name. The original supplied artwork is kept in `source/image-1.svg`.

## Files

| Folder | File | Use |
|---|---|---|
| source | image-1.svg | Original supplied artwork |
| fonts | IBM Plex Sans TTF files and OFL.txt | Font inputs for the outlined wordmark, with their license |
| ico | p6mcp.ico | Windows executable, installer, window and taskbar icon |
| png | p6mcp-icon-{16..1024}.png | Application icons at fixed sizes |
| png | p6mcp-lockup.png / @2x | Horizontal logo with name and descriptor for light backgrounds |
| png | p6mcp-lockup-on-dark.png / @2x | Horizontal logo for dark backgrounds, with a light symbol backing |
| png | p6mcp-mark.png / p6mcp-mark-on-dark.png | Cropped symbol only, 64 px tall |
| png | p6mcp-banner.png / @2x | README banner, 1280 x 320 |
| svg | p6mcp-icon.svg / p6mcp-icon-small.svg | Master icons, with simplified fine detail at 24 px and below |
| svg | p6mcp-app-icon.svg | Cropped symbol with no tile or wordmark |
| svg | p6mcp-mark*.svg | Cropped symbol in color, black and white |
| svg | p6mcp-lockup*.svg | Horizontal lockups, text outlined |
| svg | p6mcp-banner.svg | README banner master |

The generator also updates the website favicon, Apple touch icon and social sharing image.

## Generate

Install the development requirements and Pillow, then run:

`python tools/make_brand.py`

An optional argument supplies a replacement source SVG. The generator uses the font files in `assets/brand/fonts`.
IBM Plex Sans is distributed under the SIL Open Font License included beside the fonts. Generated wordmarks are SVG
paths, so displaying a logo does not require an installed font or a network request.

## Rules

- Preserve the aspect ratio, navy/cyan/red colors and transparent surroundings of the supplied mark.
- Use the horizontal lockup for the Settings window, not the complete vertical artwork at 48 px.
- Use `p6mcp-icon-small.svg` at 24 px and below. Its geometry follows the supplied symbol while omitting details that
  merge at those sizes.
- A light backing keeps the navy lines legible on dark taskbars and dark window themes.
- "Primavera" and "P6" are trademarks of Oracle. The project is not affiliated with or endorsed by Oracle.
