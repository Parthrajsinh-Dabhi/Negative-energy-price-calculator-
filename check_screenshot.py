import asyncio
from playwright.async_api import async_playwright

async def check_content():
    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=True)
        page = await browser.new_page()
        await page.goto('http://localhost:8501', wait_until='networkidle', timeout=60000)
        await page.wait_for_timeout(10000)
        content = await page.content()
        
        if 'Recommended Load-Shift Windows' in content:
            print('Found: Recommended Load-Shift Windows')
        else:
            print('NOT Found: Recommended Load-Shift Windows')
        if 'AVOID' in content or 'Avoid' in content:
            print('Found: AVOID')
        else:
            print('NOT Found: AVOID')
        if 'SHIFT_IN' in content or 'Shift In' in content:
            print('Found: SHIFT_IN')
        else:
            print('NOT Found: SHIFT_IN')
        if 'data-testid="stDataFrame"' in content:
            print('Found: stDataFrame')
        else:
            print('NOT Found: stDataFrame')
        
        # Print relevant sections
        for keyword in ['Recommended', 'AVOID', 'SHIFT_IN', 'Avoid', 'Shift In', '20:00', '22:00', 'June 17', '2026-06-17']:
            idx = content.find(keyword)
            if idx >= 0:
                print(f'  Found "{keyword}" at {idx}: ...{content[max(0,idx-50):idx+100]}...')
        
        await browser.close()

asyncio.run(check_content())