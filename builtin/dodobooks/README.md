# Dodo Books

A personal bookshelf and a shared library for DodoStack members. Install it from the Service Store.

Upload PDF, EPUB, MOBI, AZW/AZW3, FB2, TXT, RTF, DOC/DOCX, ODT, DJVU or comic archives (CBZ/CBR), up to 64 MiB per file. Original files stay available for download. Archives are read without extracting files onto the filesystem.

Choose a file and the upload form detects its title, author and description where available. Leave the title blank to use the embedded title or filename. Your entered values take precedence. Detection also works without JavaScript when the upload is submitted, including administrator uploads. Embedded cover artwork appears on the shelf; language, publisher, publication date, identifier/ISBN, subjects and PDF page count appear in book details when available. No external book catalog is contacted.

Select **Read in browser** on a book's detail page:

| Format | Browser reading |
| --- | --- |
| EPUB | Chapters in spine order, contents menu, local images and internal links |
| PDF | Browser's built-in PDF viewer |
| TXT, RTF, DOCX, ODT | Text view, split into manageable parts; complex document layout is simplified |
| FB2 | Chapters, text and embedded images |
| CBZ | Image pages in natural filename order; ComicInfo metadata |
| CBR | Image pages and ComicInfo; stored RAR entries work directly, compressed entries may require a compatible `unrar`, `unar`, `7z` or `bsdtar` backend supported by rarfile on the server |
| MOBI, AZW, AZW3 | Text for unprotected PalmDOC/uncompressed variants; other Kindle encodings may require a dedicated reader |
| DOC | Text when `antiword` is installed on the server |
| DJVU | Text when `djvutxt` is installed on the server; scanned pages need an existing text layer |

The chapter selector and previous/next links work without JavaScript. Text-size and light/dark controls remember their settings in the browser. The reader does not execute uploaded scripts, load remote images/styles or open protected content. Malformed files, unsupported variants and documents beyond reader limits retain their original download, with an explanation in the reader. Metadata detection failures do not block upload. Install the service's Python dependencies from its `requirements.txt`; additional native reader tools are optional.

Uploads default to **Private**. Only the uploader can list, read, download, edit or delete a private book. **Public** books can be read and downloaded by signed-in workspace members. The uploader can change visibility, title, author and description later. Public does not mean anonymous internet access.

When Doodle and Dodo Books are installed and enabled, Doodle's **Social** search finds books by title, author or description. Results link to book details and display available cover artwork. You see public books and your own private books, subject to your access to the Dodo Books service. Other members' private books and covers stay hidden, including from administrators.

Owners and members with the **Dodo Books library** permission can upload public books and remove public books through the workspace administration tab. This permission does not expose private books. Upload only material you are entitled to store or share.

Book metadata and files live in `instance/` and are included in offline workspace backups. Removing a book permanently removes its file. Changing a public book to private prevents future access but cannot revoke copies already downloaded.
