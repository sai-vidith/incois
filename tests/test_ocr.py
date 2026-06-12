import fitz

pdf1 = r'c:\Users\Sai Divya\Desktop\INCOIS\report_pdfs\AR_2010_20251022182004.pdf'
pdf2 = r'c:\Users\Sai Divya\Desktop\INCOIS\report_pdfs\AR_2011-12_20251022182749.pdf'

def check_pdf(path):
    print(f'\nChecking {path}')
    try:
        doc = fitz.open(path)
        print(f'Total pages: {len(doc)}')
        for i in range(min(5, len(doc))):
            text = doc[i].get_text('text')
            print(f'Page {i} text length: {len(text)}')
            images = doc[i].get_images()
            print(f'Page {i} images count: {len(images)}')
    except Exception as e:
        print(f'Error: {e}')

check_pdf(pdf1)
check_pdf(pdf2)
