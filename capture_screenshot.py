import asyncio
from playwright.async_api import async_playwright

async def capture():
    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=True)
        page = await browser.new_page()
        
        # Listen for console messages
        page.on("console", lambda msg: print(f"Console: {msg.text}"))
        page.on("pageerror", lambda err: print(f"Page error: {err}"))
        
        await page.goto('http://localhost:8502', wait_until='networkidle')
        await page.wait_for_timeout(120000)  # Wait 2 minutes for data loading
        
        # Get full page content
        content = await page.content()
        
        # Search for tab-related content
        if 'How It Works' in content:
            print("'How It Works' found in page content")
        else:
            print("'How It Works' NOT found in page content")
        
        if 'For You' in content:
            print("'For You' found in page content")
        else:
            print("'For You' NOT found in page content")
        
        if 'CHP Dispatch' in content:
            print("'CHP Dispatch' found in page content")
        else:
            print("'CHP Dispatch' NOT found in page content")
        
        # Check for role="tab"
        import re
        tabs = re.findall(r'role="tab"[^>]*>([^<]*)', content)
        for tab in tabs:
            print(f"Tab (regex): {tab}")
        
        # Check for stPlotlyChart
        if 'stPlotlyChart' in content:
            print("stPlotlyChart found in page content")
        else:
            print("stPlotlyChart NOT found in page content")
        
        # Check for error messages
        if 'stException' in content or 'stError' in content:
            print("Error elements found in page content")
        
        # Save relevant portion
        idx = content.find('Asset Profile')
        if idx > 0:
            print("=== RELEVANT CONTENT ===")
            print(content[idx:idx+5000])
        
        await browser.close()

asyncio.run(capture())