import streamlit as st
import time

st.title("Test App")
st.write("Hello World")

with st.spinner("Loading..."):
    time.sleep(2)

st.success("Done!")
st.write("If you see this, Streamlit works.")