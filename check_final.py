import asyncio
from playwright.async_api import async_playwright

async def check_content():
    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=True)
        page = await browser.new_page()
        await page.goto('http://localhost:8501', wait_until='networkidle', timeout=60000)
        await page.wait_for_timeout(60000)
        await page.screenshot(path='screenshot_final.png', full_page=True)
        content = await page.content()
        print('Content length:', len(content))
        for keyword in ['Recommended', 'AVOID', 'SHIFT_IN', 'Avoid', 'Shift In', '20:00', '21:00', '22:00', '23:00', 'August', 'data-testid', 'stDataFrame']:
            idx = content.find(keyword)
            if idx >= 0:
                print(f'  Found "{keyword}" at {idx}: ...{content[max(0,idx-50):idx+100]}...')
        await browser.close()

asyncio.run(check_content())